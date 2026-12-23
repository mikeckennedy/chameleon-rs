// Ported from Chameleon's src/chameleon/compiler.py (the error handler `visit_Macro` wraps every
// render function in, `visit_OnError`, `visit_UseInternalMacro`, `visit_UseExternalMacro`,
// `visit_DefineSlot`), modified: frames of a resumable VM instead of Python calls.

//! Running a render: the loop over its frames, calls and returns, and unwinding an error.

use std::sync::Arc;

use super::execute::execute;
use super::ops::NameInfo;
use super::program::{MAIN_ENTRY, Program};
use super::runtime::{Active, Call, Err, ErrorSite, I18n, NameValue, Runtime, Val, copy_i18n};
use super::state::{Frame, Kind, OnReturn, Unwind, VmError, VmState, helpers_of, is_plain};
use crate::output::{Mark, Output};
use crate::surrogates::Wtf8Buf;

/// Nested frames never allowed, whatever the runtime's budget (a guard against a recursion
/// limit raised so high that the frame stack would exhaust memory).
pub const MAX_FRAMES: usize = 100_000;

/// The nesting of a native partial's render ([`super::Step::Call`]), in interpreter frames:
/// `render_partial`, the template's `render`, `BaseTemplate.render` and the render function.
const PARTIAL_COST: u16 = 4;

/// Nesting below which the budget is not asked for.
const SHALLOW: usize = 64;

/// How the render stopped.
#[derive(Debug)]
pub enum Done<V> {
    Finished,
    Suspended(V),
}

/// Runs (or resumes) a render until it finishes or suspends. A suspended render continues
/// only after [`VmState::resume_with`].
pub fn run<R: Runtime>(st: &mut VmState<Val<R>>, rt: &mut R) -> Result<Done<Val<R>>, VmError<Err<R>>> {
    if st.suspended {
        return Err(VmError::Internal("run on a suspended render without resume_with"));
    }
    // Each program the render runs, held once: cloning a frame's `Arc` at every frame switch
    // would make each partial call update a count shared by every thread rendering that
    // template.
    let mut programs: Vec<Arc<Program>> = Vec::new();
    loop {
        let Some(frame) = st.frames.last_mut() else { return Ok(Done::Finished) };
        let i = if let Some(i) = programs.iter().position(|p| Arc::ptr_eq(p, &frame.program)) {
            i
        } else {
            programs.push(Arc::clone(&frame.program));
            programs.len() - 1
        };
        let program = &programs[i];
        if program.has_surrogate_text() {
            st.out.set_has_surrogates();
        }
        let mut pc = frame.pc as usize;
        let update = std::mem::take(&mut frame.pending_update);
        let shadowed = frame.shadowed.take();
        st.recent = frame.recent;
        activate(rt, st)?;
        if update && let Err(error) = rt.after_macro(shadowed) {
            unwind_error(st, rt, error)?;
            continue;
        }
        let action = match execute(program, &mut pc, st, rt) {
            Ok(action) => action,
            Err(VmError::Runtime(error)) => {
                unwind_error(st, rt, error)?;
                continue;
            }
            Err(e) => return Err(e),
        };
        match action {
            Action::Partial(call, return_pc, on_return) => {
                if rt.wants_defer() && st.can_defer() && defer_partial(st, rt, return_pc, on_return)? {
                    continue;
                }
                push_partial(st, rt, call, return_pc, on_return)?;
            }
            Action::Push(pushed) => push_frame(st, rt, pushed)?,
            Action::Pop => {
                let Some(done) = st.frames.last() else { return Err(VmError::Internal("pop without a frame")) };
                let on_return = done.on_return;
                let partial = done.kind == Kind::Partial;
                st.pop_frame();
                if partial {
                    rt.partial_returned();
                }
                match on_return {
                    OnReturn::Nothing => {}
                    OnReturn::Text(text) => {
                        if let Some(caller) = st.frames.last() {
                            st.out.push(caller.program.text(text).ok_or(VmError::Internal("text out of range"))?);
                        }
                    }
                    OnReturn::Update => {
                        if let Some(caller) = st.frames.last_mut() {
                            caller.pending_update = true;
                        }
                    }
                }
            }
            Action::Suspend(value, at) => {
                if let Some(frame) = st.frames.last_mut() {
                    frame.pc = at;
                    frame.recent = st.recent;
                }
                st.suspended = true;
                return Ok(Done::Suspended(value));
            }
        }
    }
}

/// Resumes a suspended render by raising `error` at the instruction it suspended on (the
/// awaited value failed, or the task was cancelled through `throw()`). The error unwinds
/// exactly as if that instruction had raised it: an enclosing `tal:on-error` that catches it
/// renders its fallback and the render continues; otherwise it is returned.
pub fn throw<R: Runtime>(st: &mut VmState<Val<R>>, rt: &mut R, error: Err<R>) -> Result<Done<Val<R>>, VmError<Err<R>>> {
    if !st.suspended {
        return Err(VmError::Internal("throw on a render that is not suspended"));
    }
    st.suspended = false;
    st.resume = None;
    if let Some(frame) = st.frames.last() {
        st.recent = frame.recent;
        activate(rt, st)?;
    }
    unwind_error(st, rt, error)?;
    run(st, rt)
}

pub(crate) enum Action<V> {
    /// A native partial's render: the call, where the caller continues, and what it writes
    /// when the callee returns.
    Partial(Call<V>, u32, OnReturn),
    /// A macro or slot body.
    Push(Pushed<V>),
    Pop,
    Suspend(V, u32),
}

/// What a slot body's frame gets from its fill: its own i18n settings, its helpers' settings
/// ([`super::Fill::helpers`]) and the code-block namespace it starts from ([`super::Fill::names`]).
pub(crate) type FillFrame<V> = (I18n<V>, Option<Box<I18n<V>>>, Option<V>);

/// A frame to push: the call, where the caller continues, and the frame's details.
pub(crate) struct Pushed<V> {
    pub(crate) call: Call<V>,
    /// Where the function starts.
    pub(crate) entry: u32,
    /// See [`super::MacroStep::Frame`].
    pub(crate) cost: u16,
    pub(crate) return_pc: u32,
    pub(crate) on_return: OnReturn,
    pub(crate) kind: Kind,
    pub(crate) slots: Vec<Option<V>>,
    /// For a slot body.
    pub(crate) fill: Option<FillFrame<V>>,
    /// The caller's `__token` is reset before the call (an internal macro call).
    pub(crate) reset_token: bool,
}

impl<V> Pushed<V> {
    /// A macro call (the caller's i18n settings, no slots).
    pub(crate) fn call(call: Call<V>, entry: u32, cost: u16, return_pc: u32, on_return: OnReturn) -> Self {
        Self {
            call,
            entry,
            cost,
            return_pc,
            on_return,
            kind: Kind::Render,
            slots: Vec::new(),
            fill: None,
            reset_token: false,
        }
    }
}

/// Makes the active (last) frame the runtime's.
fn activate<R: Runtime>(rt: &mut R, st: &mut VmState<Val<R>>) -> Result<(), VmError<Err<R>>> {
    let Some(frame) = st.frames.last() else { return Ok(()) };
    let i18n = frame.i18n(&st.no_i18n);
    let names = frame.extra.as_ref().and_then(|e| e.names.as_ref());
    rt.activate(Active { code: &frame.code, scope: &frame.scope, serial: frame.serial, names, i18n })
        .map_err(VmError::Runtime)?;
    if st.helpers_any {
        activate_helpers(rt, st).map_err(VmError::Runtime)?;
    }
    Ok(())
}

/// After [`activate`], in a render where a slot body's helpers have settings of their own:
/// tells the runtime when the active frame is such a body, or the frame after one.
#[cold]
#[inline(never)]
fn activate_helpers<R: Runtime>(rt: &mut R, st: &mut VmState<Val<R>>) -> Result<(), Err<R>> {
    let Some(frame) = st.frames.last() else { return Ok(()) };
    let helpers = helpers_of(frame);
    if helpers.is_some() || st.helpers_on {
        st.helpers_on = helpers.is_some();
        rt.i18n_changed(frame.i18n(&st.no_i18n), helpers)?;
    }
    Ok(())
}

/// The active frame's i18n settings changed.
pub(crate) fn i18n_changed<R: Runtime>(st: &mut VmState<Val<R>>, rt: &mut R) -> Result<(), Err<R>> {
    let Some(frame) = st.frames.last() else { return Ok(()) };
    let helpers = helpers_of(frame);
    st.helpers_on = helpers.is_some();
    rt.i18n_changed(frame.i18n(&st.no_i18n), helpers)
}

/// A native partial started as a render of its own (opt-in concurrency): its placeholder
/// is written where its output goes, and the caller continues. False if the runtime runs it
/// in a frame after all.
#[cold]
#[inline(never)]
fn defer_partial<R: Runtime>(
    st: &mut VmState<Val<R>>,
    rt: &mut R,
    return_pc: u32,
    on_return: OnReturn,
) -> Result<bool, VmError<Err<R>>> {
    let placeholder = match rt.defer_partial() {
        Ok(Some(p)) => p,
        Ok(None) => return Ok(false),
        Err(error) => {
            unwind_error(st, rt, error)?;
            return Ok(true);
        }
    };
    let recent = st.recent;
    let Some(caller) = st.frames.last_mut() else { return Err(VmError::Internal("call without a caller")) };
    caller.pc = return_pc;
    caller.recent = recent;
    st.out.push(&placeholder);
    if let OnReturn::Text(text) = on_return {
        let program = Arc::clone(&caller.program);
        st.out.push(program.text(text).ok_or(VmError::Internal("text out of range"))?);
    }
    Ok(true)
}

/// Pushes a native partial's frame: its main function, no i18n settings, no slots.
fn push_partial<R: Runtime>(
    st: &mut VmState<Val<R>>,
    rt: &mut R,
    call: Call<Val<R>>,
    return_pc: u32,
    on_return: OnReturn,
) -> Result<(), VmError<Err<R>>> {
    let recent = st.recent;
    let Some(caller) = st.frames.last_mut() else { return Err(VmError::Internal("call without a caller")) };
    caller.pc = return_pc;
    caller.recent = recent;
    let depth = caller.depth + usize::from(PARTIAL_COST);
    match check_depth(st, rt, depth) {
        Ok(true) => {}
        refused => {
            rt.partial_refused();
            return refused.map(|_| ());
        }
    }
    let serial = st.next_serial();
    st.frames.push(Frame {
        program: call.program,
        pc: MAIN_ENTRY,
        code: call.code,
        scope: call.scope,
        kind: Kind::Partial,
        on_return,
        unwind_base: st.unwind.len(),
        recent: 0,
        fallback: Mark::default(),
        serial,
        pending_update: false,
        shadowed: None,
        depth,
        extra: None,
    });
    rt.partial_entered();
    Ok(())
}

/// Pushes a frame for a macro or a slot body.
fn push_frame<R: Runtime>(st: &mut VmState<Val<R>>, rt: &mut R, pushed: Pushed<Val<R>>) -> Result<(), VmError<Err<R>>> {
    let Pushed { call, entry, cost, return_pc, on_return, kind, slots, fill, reset_token } = pushed;
    if reset_token {
        st.recent = 0;
    }
    let recent = st.recent;
    let Some(caller) = st.frames.last_mut() else { return Err(VmError::Internal("call without a caller")) };
    caller.pc = return_pc;
    caller.recent = recent;
    let depth = caller.depth + usize::from(cost);
    if !check_depth(st, rt, depth)? {
        return Ok(());
    }
    let Some(caller) = st.frames.last() else { return Err(VmError::Internal("call without a caller")) };
    let (i18n, helpers, names) =
        if let Some(fill) = fill { fill } else { (copy_i18n(caller.i18n(&st.no_i18n), rt), None, None) };
    let extra = if kind == Kind::Fill || !is_plain(&i18n) || !slots.is_empty() {
        let mut extra = st.extra(i18n, slots, helpers);
        extra.names = names;
        Some(extra)
    } else {
        None
    };
    let serial = st.next_serial();
    st.frames.push(Frame {
        program: call.program,
        pc: entry,
        code: call.code,
        scope: call.scope,
        kind,
        on_return,
        unwind_base: st.unwind.len(),
        recent: 0,
        fallback: Mark::default(),
        serial,
        pending_update: false,
        shadowed: None,
        depth,
        extra,
    });
    Ok(())
}

/// Room for a frame at nesting `depth` ([`super::Errors::frame_budget`]); the recursion error if
/// not.
#[inline]
fn check_depth<R: Runtime>(st: &mut VmState<Val<R>>, rt: &mut R, depth: usize) -> Result<bool, VmError<Err<R>>> {
    if depth <= SHALLOW && st.frames.len() < MAX_FRAMES {
        return Ok(true);
    }
    check_deep_nesting(st, rt, depth)
}

/// [`check_depth`] past the depths that need no look at the budget.
#[cold]
#[inline(never)]
fn check_deep_nesting<R: Runtime>(st: &mut VmState<Val<R>>, rt: &mut R, depth: usize) -> Result<bool, VmError<Err<R>>> {
    let too_deep = st.frames.len() >= MAX_FRAMES
        || (depth > SHALLOW && depth > *st.budget.get_or_insert_with(|| rt.frame_budget()));
    if too_deep {
        let error = rt.recursion_error();
        unwind_error(st, rt, error)?;
    }
    Ok(!too_deep)
}

/// An error raised in the active frame: the innermost `tal:on-error` of the frame gets it, if
/// it can be caught, or the frame ends (recording the error, unless it rendered the slot body
/// that failed) and its caller is tried.
///
/// Catching drops every unwind entry above the handler's own, without restoring anything:
/// Chameleon's generated code has no `try/finally`, so a failed body's `tal:define` and loop
/// names (and i18n settings) keep their values, while cached values, omit tests, switches,
/// attribute marks and translation streams simply go. The output is truncated to the frame's
/// fallback mark.
#[cold]
#[inline(never)]
fn unwind_error<R: Runtime>(st: &mut VmState<Val<R>>, rt: &mut R, mut error: Err<R>) -> Result<(), VmError<Err<R>>> {
    // Whether the frame just popped was a slot body: its caller stopped at `define-slot`, which
    // has no expression, so the caller's last token is stale and isn't recorded.
    let mut from_fill = false;
    let like_chameleon = rt.slot_error_sites_like_chameleon();
    loop {
        let Some(frame) = st.frames.last_mut() else { return Err(VmError::Runtime(error)) };
        let base = frame.unwind_base;
        let handler = st
            .unwind
            .get(base..)
            .and_then(|entries| entries.iter().rposition(|e| matches!(e, Unwind::Try { .. })).map(|i| base + i));
        if let Some(at) = handler
            && rt.is_catchable(&error)
        {
            let Some(&Unwind::Try { handler, name }) = st.unwind.get(at) else {
                return Err(VmError::Internal("handler vanished"));
            };
            // Settings changed inside keep their values (no `finally`): the runtime must see
            // the frame's settings as they are now.
            let changed = st.unwind[at..].iter().any(|e| matches!(e, Unwind::I18n(_)));
            unfinished_names(&mut st.unwind, at, &st.out);
            let abandoned = st.unwind[at..].iter().find_map(|e| match e {
                Unwind::Translate { mark, .. } | Unwind::Name { mark, .. } => Some(*mark),
                _ => None,
            });
            st.unwind.truncate(at);
            if let Some(frame) = st.frames.last_mut() {
                frame.pc = handler;
            }
            if changed {
                i18n_changed(st, rt).map_err(VmError::Runtime)?;
            }
            match rt.catch(&error, name, ErrorSite::unpack(st.recent)) {
                Ok(()) => {
                    let Some(frame) = st.frames.last_mut() else { return Err(VmError::Internal("no frame")) };
                    // `del __stream[__fallback:]` on the stream of the handler's site: the
                    // translation streams opened inside the body are abandoned, whatever the
                    // register says (it may have been set inside one of them, as a length of
                    // that stream).
                    let cut = abandoned.map_or(frame.fallback, |m| m.min(frame.fallback));
                    st.out.truncate(cut);
                    frame.recent = st.recent;
                    return Ok(());
                }
                // Raised by the handler itself (outside the protected body): keep unwinding.
                Err(e) => {
                    error = e;
                    continue;
                }
            }
        }
        let kind = frame.kind;
        let records = if like_chameleon { kind != Kind::Fill } else { !from_fill };
        if records {
            rt.record_error(&error, ErrorSite::unpack(st.recent));
        }
        from_fill = kind == Kind::Fill;
        st.pop_frame();
        if kind == Kind::Partial {
            error = rt.partial_failed(error);
        }
        let Some(caller) = st.frames.last_mut() else { return Err(VmError::Runtime(error)) };
        caller.pending_update = false;
        caller.shadowed = None;
        st.recent = caller.recent;
        activate(rt, st)?;
    }
}

/// An error caught above unfinished `i18n:name` streams (the entries from `from` up): each
/// name's mapping value becomes its stream, a list of what was appended to it (its text up
/// to the next stream opened inside it).
fn unfinished_names<V>(unwind: &mut [Unwind<V>], from: usize, out: &Output) {
    let Some(dropped) = unwind.get(from..) else { return };
    let marks: Vec<Mark> = dropped
        .iter()
        .filter_map(|e| match e {
            Unwind::Translate { mark, .. } | Unwind::Name { mark, .. } => Some(*mark),
            _ => None,
        })
        .collect();
    let mut names = Vec::new();
    for (i, e) in dropped.iter().filter(|e| matches!(e, Unwind::Translate { .. } | Unwind::Name { .. })).enumerate() {
        if let Unwind::Name { mark, program, info, .. } = e {
            let end = marks.get(i + 1).copied().unwrap_or_else(|| out.mark());
            let text = out.as_bytes().get(mark.position()..end.position()).unwrap_or_default();
            let pieces = Wtf8Buf::from_bytes(text.to_vec()).filter(|t| !t.is_empty()).into_iter().collect();
            names.push((Arc::clone(program), *info, pieces));
        }
    }
    let (kept, _) = unwind.split_at_mut(from);
    for (program, info, pieces) in names {
        if let Some(n) = program.tables.names.get(info as usize) {
            set_name(kept, &program, n, NameValue::Pieces(pieces));
        }
    }
}

/// Stores an `i18n:name`'s value in its translation: the innermost open one of this program
/// with that index (a slot body's names belong to its defining function's).
pub(crate) fn set_name<V>(unwind: &mut [Unwind<V>], program: &Arc<Program>, n: &NameInfo, value: NameValue) {
    let entry = unwind.iter_mut().rev().find_map(|e| match e {
        Unwind::Translate { translation: t, .. } if Arc::ptr_eq(&t.program, program) && t.info == n.translate => {
            Some(&mut t.names)
        }
        _ => None,
    });
    if let Some(slot) = entry.and_then(|names| names.get_mut(n.index as usize)) {
        *slot = value;
    }
}
