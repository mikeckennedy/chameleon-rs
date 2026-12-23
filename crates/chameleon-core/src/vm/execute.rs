// Ported from Chameleon's src/chameleon/compiler.py (`Compiler.visit_Repeat`,
// `_enter_assignment`, `_leave_assignment`, `visit_Assignment`, `visit_Define`,
// `visit_Content`, `visit_Attribute`, `visit_DictAttributes`, `visit_Cache`, `visit_Cancel`,
// `visit_Condition`, `visit_OnError`, `visit_CodeBlock`, `emit_bool`, `visit_UseInternalMacro`,
// `visit_UseExternalMacro`, `visit_DefineSlot`, the slot resolution at the start of every
// macro function, `visit_Translate`, `visit_Name`, `visit_Domain`, `visit_TxContext`,
// `visit_Target`, and `ExpressionTransform.visit_Translate`), modified: implemented as
// bytecode run by a resumable VM.

//! The instructions: what each [`Op`] does.

use std::sync::Arc;

use super::ops::{AttrInfo, AttrKind, I18nKey, LoopInfo, Op, Stage, TextRef, TrValue, Visibility};
use super::program::Program;
use super::run::{Action, Pushed, i18n_changed, set_name};
use super::runtime::{
    Call, Countdown, Emitted, Err, ErrorSite, Fill, I18n, MacroStep, Msgid, NameValue, Runtime, Step, Translation, Val,
    copy_i18n,
};
use super::state::{Backup, Frame, Kind, OnReturn, OpenTranslation, Unwind, VmError, VmState, helpers_of};
use crate::escape::Escape;
use crate::expr::ExprId;
use crate::output::Mark;
use crate::surrogates::Wtf8Buf;

/// Evaluates an expression for an instruction, or returns the action that leaves it (a
/// suspension restarts the instruction; frame calls are only valid where `$call` says).
macro_rules! eval_or_leave {
    ($st:expr, $rt:expr, $pc:expr, $expr:expr, $emitted:expr, $call:expr) => {
        match value_of($st, $rt, $expr, $emitted)? {
            Step::Ready(v) => v,
            Step::Suspend(v) => return Ok(Action::Suspend(v, *$pc as u32)),
            Step::Call(call) => return $call(call),
        }
    };
}

#[allow(clippy::cast_possible_truncation)] // instruction indices fit in u32 (checked at build)
#[allow(clippy::too_many_lines)] // one arm per instruction
#[inline(always)]
#[allow(clippy::inline_always)] // one call site (`run`), which LLVM doesn't inline by itself
pub(crate) fn execute<R: Runtime>(
    program: &Arc<Program>,
    pc: &mut usize,
    st: &mut VmState<Val<R>>,
    rt: &mut R,
) -> Result<Action<Val<R>>, VmError<Err<R>>> {
    let rt_err = VmError::Runtime;
    let no_call = |_| Err(VmError::Internal("frame call where a value is needed"));
    loop {
        let Some(op) = program.ops.get(*pc) else { return Err(VmError::Internal("pc out of range")) };
        match *op {
            Op::Text(r) => st.out.push(text(program, r)?),
            Op::Emit { expr, esc, stage } => {
                let value = match value_of(st, rt, expr, true)? {
                    Step::Ready(v) => v,
                    Step::Suspend(v) => match defer_emitted(st, rt, v, esc, stage)? {
                        None => {
                            *pc += 1;
                            continue;
                        }
                        Some(v) => return Ok(Action::Suspend(v, *pc as u32)),
                    },
                    Step::Call(call) => return Ok(Action::Partial(call, *pc as u32 + 1, OnReturn::Nothing)),
                };
                rt.emit(value, esc, stage, &mut st.out).map_err(rt_err)?;
            }
            Op::EmitIfTrue { expr, esc, stage } => {
                let value = eval_or_leave!(st, rt, pc, expr, false, no_call);
                if rt.truthy(&value).map_err(rt_err)? {
                    rt.emit(value, esc, stage, &mut st.out).map_err(rt_err)?;
                }
            }
            Op::Attr { expr, esc, prefix, suffix } => {
                let value = match value_of(st, rt, expr, true)? {
                    Step::Ready(v) => v,
                    Step::Suspend(v) => return Ok(Action::Suspend(v, *pc as u32)),
                    Step::Call(call) => {
                        st.out.push(text(program, prefix)?);
                        return Ok(Action::Partial(call, *pc as u32 + 1, OnReturn::Text(suffix)));
                    }
                };
                let mark = st.out.mark();
                st.out.push(text(program, prefix)?);
                match rt.emit(value, esc, Stage::Lone, &mut st.out).map_err(rt_err)? {
                    Emitted::Nothing => st.out.truncate(mark),
                    Emitted::Value | Emitted::True => st.out.push(text(program, suffix)?),
                }
            }
            Op::Content { expr, esc, end } => {
                let value =
                    eval_or_leave!(st, rt, pc, expr, true, |call| Ok(Action::Partial(call, end, OnReturn::Nothing)));
                if !rt.is_default(&value) {
                    rt.emit(value, esc, Stage::Content, &mut st.out).map_err(rt_err)?;
                    *pc = end as usize;
                    continue;
                }
            }
            Op::JumpIfNot { expr, target } => {
                let value = eval_or_leave!(st, rt, pc, expr, false, no_call);
                if !rt.truthy(&value).map_err(rt_err)? {
                    *pc = target as usize;
                    continue;
                }
            }
            Op::LoopStart { info, expr, next } => {
                let li = program.tables.loops.get(info as usize).ok_or(VmError::Internal("bad loop"))?;
                // Chameleon backs the names up before evaluating the iterable (a global loop
                // takes no backups), and binds them to None after registering the loop with
                // `repeat`.
                let mut backups = Vec::new();
                if li.visibility == Visibility::Local {
                    backups.reserve(li.names.len());
                    for &name in &li.names {
                        backups.push(rt.lookup(name).map_err(rt_err)?);
                    }
                }
                let iterable = eval_or_leave!(st, rt, pc, expr, false, no_call);
                if li.visibility == Visibility::Local {
                    // An enclosing loop of the same name (a recursive macro) gets its repeat
                    // item back when this one ends; kept after the name backups.
                    let running: Vec<&Val<R>> = st
                        .unwind
                        .iter()
                        .filter_map(|u| if let Unwind::Loop { iterator, .. } = u { Some(iterator) } else { None })
                        .collect();
                    let outer = if running.is_empty() {
                        None
                    } else {
                        rt.running_repeat(&li.names, &running).map_err(rt_err)?
                    };
                    backups.push(outer);
                }
                let (iterator, index) = rt.repeat(&li.names, iterable).map_err(rt_err)?;
                for &name in &li.names {
                    rt.set_null(name).map_err(rt_err)?;
                }
                let item = rt.next(&iterator).map_err(rt_err)?;
                st.unwind.push(Unwind::Loop { iterator, index, backups });
                *pc = bind_or_exit(st, rt, li, item, *pc + 1, next as usize + 1)?;
                continue;
            }
            Op::LoopNext { info, body } => {
                let li = program.tables.loops.get(info as usize).ok_or(VmError::Internal("bad loop"))?;
                let Some(Unwind::Loop { iterator, index, .. }) = st.unwind.last() else {
                    return Err(VmError::Internal("loop_next without its loop"));
                };
                // Chameleon runs `index -= 1; if index > 0: __append(whitespace)` and then
                // fetches the next item. The countdown is computed first (it is what can raise
                // first), but nothing is changed until the fetch has succeeded.
                let countdown = match index {
                    Countdown::Int(n) => Countdown::Int(n.saturating_sub(1)),
                    Countdown::Value(v) => Countdown::Value(rt.countdown(v).map_err(rt_err)?),
                };
                let item = rt.next(iterator).map_err(rt_err)?;
                let more = match countdown {
                    Countdown::Int(n) => {
                        set_index(st, Countdown::Int(n));
                        n > 0
                    }
                    Countdown::Value((v, more)) => {
                        set_index(st, Countdown::Value(v));
                        more
                    }
                };
                if more {
                    st.out.push(text(program, li.whitespace)?);
                }
                *pc = bind_or_exit(st, rt, li, item, body as usize, *pc + 1)?;
                continue;
            }
            Op::Define { info, expr } => {
                let d = program.tables.defines.get(info as usize).ok_or(VmError::Internal("bad define"))?;
                let mut backups = Vec::new();
                if d.visibility == Visibility::Local {
                    backups.reserve(d.names.len());
                    for &name in &d.names {
                        backups.push(rt.lookup(name).map_err(rt_err)?);
                    }
                }
                let value = eval_or_leave!(st, rt, pc, expr, false, no_call);
                rt.define(&d.names, value, d.visibility).map_err(rt_err)?;
                if d.visibility == Visibility::Local {
                    st.unwind.push(Unwind::Define { backups });
                }
            }
            Op::Undefine { info } => {
                let d = program.tables.defines.get(info as usize).ok_or(VmError::Internal("bad define"))?;
                let Some(Unwind::Define { backups }) = st.unwind.pop() else {
                    return Err(VmError::Internal("undefine without its define"));
                };
                for (&name, backup) in d.names.iter().zip(backups) {
                    rt.restore(name, backup).map_err(rt_err)?;
                }
            }
            Op::OmitTest { expr } => {
                let value = eval_or_leave!(st, rt, pc, expr, false, no_call);
                let omit = rt.truthy(&value).map_err(rt_err)?;
                st.unwind.push(Unwind::Omit(omit));
            }
            Op::JumpIfOmitted { target } => {
                let Some(Unwind::Omit(omit)) = st.unwind.last() else {
                    return Err(VmError::Internal("omit check without its test"));
                };
                if *omit {
                    *pc = target as usize;
                    continue;
                }
            }
            Op::PopOmit => {
                let Some(Unwind::Omit(_)) = st.unwind.pop() else {
                    return Err(VmError::Internal("pop_omit without its test"));
                };
            }
            Op::CacheValue { expr } => {
                let value = eval_or_leave!(st, rt, pc, expr, false, no_call);
                st.unwind.push(Unwind::Value(value));
            }
            Op::PopValues { n } => {
                for _ in 0..n {
                    let Some(Unwind::Value(_)) = st.unwind.pop() else {
                        return Err(VmError::Internal("pop_values without its values"));
                    };
                }
            }
            Op::AttrStatic { info, cached } => {
                let a = program.tables.attrs.get(info as usize).ok_or(VmError::Internal("bad attribute"))?;
                if !filtered(program, st, rt, program.text_str(a.name), a.filters, cached)? {
                    st.out.push(text(program, a.prefix)?);
                }
            }
            Op::AttrValue { info, kind, cached } => {
                let a = program.tables.attrs.get(info as usize).ok_or(VmError::Internal("bad attribute"))?;
                let (expr, emitted) = match kind {
                    AttrKind::Subst { expr, .. } => (expr, a.filters.1 == 0),
                    AttrKind::Boolean { expr } => (expr, false),
                };
                let value = match value_of(st, rt, expr, emitted)? {
                    Step::Ready(v) => v,
                    Step::Suspend(v) => return Ok(Action::Suspend(v, *pc as u32)),
                    Step::Call(call) => {
                        st.out.push(text(program, a.prefix)?);
                        return Ok(Action::Partial(call, *pc as u32 + 1, OnReturn::Text(a.suffix)));
                    }
                };
                let mark = st.out.mark();
                // As `__quote`, which drops the attribute for `None` first, also where `None` is
                // the default marker.
                let is_default =
                    rt.is_default(&value) && (matches!(kind, AttrKind::Boolean { .. }) || !rt.is_none(&value));
                let as_written = if is_default { a.as_written } else { None };
                st.out.push(text(program, as_written.unwrap_or(a.prefix))?);
                let written = if as_written.is_some() {
                    true
                } else if is_default {
                    match a.default {
                        Some(d) => {
                            st.out.push(text(program, d)?);
                            true
                        }
                        None => false,
                    }
                } else {
                    match kind {
                        AttrKind::Subst { esc, .. } => {
                            rt.emit(value, esc, Stage::Lone, &mut st.out).map_err(rt_err)? == Emitted::Value
                        }
                        AttrKind::Boolean { .. } => {
                            let on = rt.truthy(&value).map_err(rt_err)?;
                            if on {
                                st.out.push(text(program, a.name)?);
                            }
                            on
                        }
                    }
                };
                if !written || filtered(program, st, rt, program.text_str(a.name), a.filters, cached)? {
                    st.out.truncate(mark);
                } else if as_written.is_none() {
                    st.out.push(text(program, a.suffix)?);
                }
            }
            Op::AttrLone { expr, esc, info, boolean, cached } => {
                let a = program.tables.attrs.get(info as usize).ok_or(VmError::Internal("bad attribute"))?;
                let value = eval_or_leave!(st, rt, pc, expr, false, no_call);
                if boolean && !rt.truthy(&value).map_err(rt_err)? {
                    // A false part is `None`: the attribute is dropped.
                } else {
                    let start = st.out.mark();
                    st.out.push(text(program, a.prefix)?);
                    let value_at = st.out.mark();
                    let stage = if boolean { Stage::Bool } else { Stage::Lone };
                    match rt.emit(value, esc, stage, &mut st.out).map_err(rt_err)? {
                        Emitted::Nothing => st.out.truncate(start),
                        Emitted::Value => finish_attr(program, st, rt, a, start, value_at, Finish::Keep, cached)?,
                        Emitted::True => finish_attr(program, st, rt, a, start, value_at, Finish::Name, cached)?,
                    }
                }
            }
            Op::AttrBegin { info } => {
                let a = program.tables.attrs.get(info as usize).ok_or(VmError::Internal("bad attribute"))?;
                let start = st.out.mark();
                st.out.push(text(program, a.prefix)?);
                let value = st.out.mark();
                st.unwind.push(Unwind::Attr { start, value });
            }
            Op::AttrEnd { info, boolean, cached } => {
                let a = program.tables.attrs.get(info as usize).ok_or(VmError::Internal("bad attribute"))?;
                let Some(Unwind::Attr { start, value }) = st.unwind.pop() else {
                    return Err(VmError::Internal("attr_end without its attribute"));
                };
                let finish = if boolean { Finish::Mixed } else { Finish::Keep };
                finish_attr(program, st, rt, a, start, value, finish, cached)?;
            }
            Op::AttrDict { info, index, cached } => {
                let d = program.tables.dicts.get(info as usize).ok_or(VmError::Internal("bad dictionary"))?;
                let exclude: Vec<&str> = d.exclude.iter().map(|&r| program.text_str(r)).collect();
                let bool_names: Vec<&str> = d.bool_names.iter().map(|&r| program.text_str(r)).collect();
                let dict = cached_value(&st.unwind, cached, index)?;
                rt.attr_dict(dict, &exclude, &bool_names, &mut st.out).map_err(rt_err)?;
            }
            Op::Switch { expr } => {
                let value = eval_or_leave!(st, rt, pc, expr, false, no_call);
                st.unwind.push(Unwind::Switch(Some(value)));
            }
            Op::PopSwitch => {
                let Some(Unwind::Switch(_)) = st.unwind.pop() else {
                    return Err(VmError::Internal("pop_switch without its switch"));
                };
            }
            Op::CaseTest { expr, no_match, matched } => {
                let base = st.frame_base();
                let switch = st.unwind[base..].iter().rposition(|e| matches!(e, Unwind::Switch(_)));
                let Some(at) = switch.map(|i| base + i) else {
                    return Err(missing_switch(st, rt, base, expr));
                };
                if matches!(st.unwind.get(at), Some(Unwind::Switch(None))) {
                    *pc = no_match as usize;
                    continue;
                }
                let awaited = st.resume.is_some();
                let value = eval_or_leave!(st, rt, pc, expr, false, no_call);
                let Some(Unwind::Switch(Some(switch))) = st.unwind.get(at) else {
                    return Err(VmError::Internal("case without its switch"));
                };
                let equal = rt.case_compare(&value, Some(switch)).map_err(rt_err)?;
                if rt.is_false(&equal) {
                    // The next instruction, `CaseDefault`, evaluates the expression again (as
                    // Chameleon does), but an awaited value is awaited once: it takes this one.
                    if awaited {
                        st.resume = Some(value);
                    }
                } else if rt.truthy(&equal).map_err(rt_err)? {
                    st.unwind[at] = Unwind::Switch(None);
                    *pc = matched as usize;
                    continue;
                } else {
                    *pc = no_match as usize;
                    continue;
                }
            }
            Op::CaseDefault { expr, no_match } => {
                let value = eval_or_leave!(st, rt, pc, expr, false, no_call);
                let equal = rt.case_compare(&value, None).map_err(rt_err)?;
                if rt.truthy(&equal).map_err(rt_err)? {
                    let base = st.frame_base();
                    if let Some(i) = st.unwind[base..].iter().rposition(|e| matches!(e, Unwind::Switch(_))) {
                        st.unwind[base + i] = Unwind::Switch(None);
                    }
                } else {
                    *pc = no_match as usize;
                    continue;
                }
            }
            Op::Try { handler, name } => {
                let mark = st.out.mark();
                if let Some(frame) = st.frames.last_mut() {
                    frame.fallback = mark;
                }
                st.unwind.push(Unwind::Try { handler, name });
            }
            Op::EndTry { end } => {
                let Some(Unwind::Try { .. }) = st.unwind.pop() else {
                    return Err(VmError::Internal("end_try without its try"));
                };
                *pc = end as usize;
                continue;
            }
            Op::Exec { expr } => {
                let _ = eval_or_leave!(st, rt, pc, expr, false, no_call);
            }
            Op::DefineText { .. }
            | Op::ContentTranslate { .. }
            | Op::PopSlots { .. }
            | Op::DefineSlot { .. }
            | Op::FillSlot { .. }
            | Op::UseMacro { .. }
            | Op::CallMacro { .. }
            | Op::I18nSet { .. }
            | Op::Target { .. }
            | Op::I18nRestore
            | Op::TranslateBegin { .. }
            | Op::TranslateEnd { .. }
            | Op::NameBegin { .. }
            | Op::NameEnd { .. }
            | Op::TrValue { .. }
            | Op::CaptureBegin
            | Op::CaptureEnd { .. }
            | Op::AttrTranslate { .. }
            | Op::InterpTranslate { .. } => match execute_rare(program, op, *pc, st, rt)? {
                Flow::Next => {}
                Flow::Jump(to) => {
                    *pc = to;
                    continue;
                }
                Flow::Leave(action) => return Ok(action),
            },
            Op::End => {
                if st.unwind.len() != st.frame_base() {
                    return Err(VmError::Internal("frame ended with entries on the unwind stack"));
                }
                return Ok(Action::Pop);
            }
        }
        *pc += 1;
    }
}

/// A resumed value, or a fresh evaluation. Inlined into every instruction that evaluates:
/// an out-of-line call per expression measurably slows the listing benchmark.
#[inline(always)]
#[allow(clippy::inline_always)] // measured
fn value_of<R: Runtime>(
    st: &mut VmState<Val<R>>,
    rt: &mut R,
    expr: ExprId,
    emitted: bool,
) -> Result<Step<Val<R>>, VmError<Err<R>>> {
    if let Some(v) = st.resume.take() {
        return Ok(Step::Ready(v));
    }
    st.note_evaluated(expr);
    rt.eval(expr, emitted).map_err(VmError::Runtime)
}

/// The error for a `tal:case` in a frame without a `tal:switch`. The case's own expression isn't
/// evaluated, so the report would name the one before it: it names the case instead, unless a
/// `tal:on-error` of this frame can catch the error, whose `error.lineno` is Chameleon's.
#[cold]
#[inline(never)]
fn missing_switch<R: Runtime>(st: &mut VmState<Val<R>>, rt: &mut R, base: usize, case: ExprId) -> VmError<Err<R>> {
    if !st.unwind[base..].iter().any(|e| matches!(e, Unwind::Try { .. })) {
        st.note_evaluated(case);
    }
    VmError::Runtime(rt.missing_switch(case))
}

fn text<E>(program: &Program, r: TextRef) -> Result<&[u8], VmError<E>> {
    program.text(r).ok_or(VmError::Internal("text out of range"))
}

/// An emitted value the render would suspend on: written as a placeholder if the output is
/// final and the runtime defers it (opt-in concurrency; `None`), else given back to suspend on.
/// Out of line to keep the instruction loop small.
#[cold]
#[inline(never)]
fn defer_emitted<R: Runtime>(
    st: &mut VmState<Val<R>>,
    rt: &mut R,
    value: Val<R>,
    esc: Escape,
    stage: Stage,
) -> Result<Option<Val<R>>, VmError<Err<R>>> {
    if !st.can_defer() {
        return Ok(Some(value));
    }
    match rt.defer_value(value, esc, stage, ErrorSite::unpack(st.recent)).map_err(VmError::Runtime)? {
        Ok(placeholder) => {
            st.out.push(&placeholder);
            Ok(None)
        }
        Err(value) => Ok(Some(value)),
    }
}

fn set_index<V>(st: &mut VmState<V>, new: Countdown<V>) {
    if let Some(Unwind::Loop { index, .. }) = st.unwind.last_mut() {
        *index = new;
    }
}

/// Binds a fetched item and returns `body`, or (no item) ends the loop, restoring the names
/// in order, and returns `exit`. A global loop has nothing to restore and ends with
/// [`super::Loops::missing_backup`].
fn bind_or_exit<R: Runtime>(
    st: &mut VmState<Val<R>>,
    rt: &mut R,
    li: &LoopInfo,
    item: Option<Val<R>>,
    body: usize,
    exit: usize,
) -> Result<usize, VmError<Err<R>>> {
    if let Some(item) = item {
        rt.assign(&li.names, item, li.visibility).map_err(VmError::Runtime)?;
        return Ok(body);
    }
    let Some(Unwind::Loop { backups, .. }) = st.unwind.pop() else {
        return Err(VmError::Internal("loop exit without its loop"));
    };
    if li.visibility == Visibility::Global {
        let first = li.names.first().copied().ok_or(VmError::Internal("loop without names"))?;
        return Err(VmError::Runtime(rt.missing_backup(first)));
    }
    // The name backups, then the enclosing loop's repeat item (see `Op::LoopStart`).
    let mut backups = backups.into_iter();
    for (&name, backup) in li.names.iter().zip(backups.by_ref()) {
        rt.restore(name, backup).map_err(VmError::Runtime)?;
    }
    if let Some(Some(outer)) = backups.next() {
        rt.restore_repeat(&li.names, outer).map_err(VmError::Runtime)?;
    }
    Ok(exit)
}

/// `name in chain(*dicts)` for an attribute's filters.
fn filtered<R: Runtime>(
    program: &Program,
    st: &VmState<Val<R>>,
    rt: &mut R,
    name: &str,
    filters: (u32, u32),
    cached: u32,
) -> Result<bool, VmError<Err<R>>> {
    let (start, len) = (filters.0 as usize, filters.1 as usize);
    let list = program.tables.filters.get(start..start + len).ok_or(VmError::Internal("bad filters"))?;
    for &k in list {
        if rt.yields_name(cached_value(&st.unwind, cached, k)?, name).map_err(VmError::Runtime)? {
            return Ok(true);
        }
    }
    Ok(false)
}

/// The `index`th of the `cached` start-tag dictionaries (the top of the unwind stack).
fn cached_value<V, E>(unwind: &[Unwind<V>], cached: u32, index: u32) -> Result<&V, VmError<E>> {
    let at = unwind.len().checked_sub(cached as usize).ok_or(VmError::Internal("missing cached values"))?;
    match unwind.get(at + index as usize) {
        Some(Unwind::Value(v)) => Ok(v),
        _ => Err(VmError::Internal("missing cached value")),
    }
}

/// How [`finish_attr`] treats a written attribute value.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Finish {
    /// Keep the value as written.
    Keep,
    /// The value is true: write the attribute's name instead (a boolean attribute).
    Name,
    /// A boolean attribute's mixed interpolation (always a `str`): empty drops the attribute,
    /// anything else becomes the name.
    Mixed,
}

/// A boolean or filtered attribute whose value has been written after `value`: dropped if a
/// filter has the name, otherwise finished as `finish` says.
#[allow(clippy::too_many_arguments)]
fn finish_attr<R: Runtime>(
    program: &Program,
    st: &mut VmState<Val<R>>,
    rt: &mut R,
    a: &AttrInfo,
    start: Mark,
    value: Mark,
    finish: Finish,
    cached: u32,
) -> Result<(), VmError<Err<R>>> {
    // `if __attr is not None and name not in chain(...)`: the filter is only consulted for a
    // value that is not `None`. The boolean engine (`literal_false=False`) turns a false
    // *result* into `None`, which drops the attribute.
    if finish == Finish::Mixed && st.out.mark() == value {
        st.out.truncate(start);
        return Ok(());
    }
    if filtered(program, st, rt, program.text_str(a.name), a.filters, cached)? {
        st.out.truncate(start);
        return Ok(());
    }
    if finish != Finish::Keep {
        st.out.truncate(value);
        st.out.push(text(program, a.name)?);
    }
    st.out.push(text(program, a.suffix)?);
    Ok(())
}

/// What [`execute_rare`] did.
enum Flow<V> {
    Next,
    /// Go on at this instruction. (`pc` is passed by value: taking its address would keep
    /// it in memory in [`execute`]'s loop, which measurably slows the listing benchmark.)
    Jump(usize),
    Leave(Action<V>),
}

/// [`eval_or_leave`] for [`execute_rare`] (`pc` by value).
macro_rules! eval_or_leave_rare {
    ($st:expr, $rt:expr, $pc:expr, $expr:expr, $emitted:expr, $call:expr) => {
        match value_of($st, $rt, $expr, $emitted)? {
            Step::Ready(v) => v,
            Step::Suspend(v) => return Ok(Flow::Leave(Action::Suspend(v, $pc as u32))),
            Step::Call(call) => return $call(call),
        }
    };
}

/// The instructions of macros, slots and translation, out of [`execute`]'s loop: inline, they
/// make the loop's code measurably slower for every instruction.
#[cold]
#[inline(never)]
#[allow(clippy::cast_possible_truncation)] // instruction indices fit in u32 (checked at build)
#[allow(clippy::too_many_lines)] // one arm per instruction
fn execute_rare<R: Runtime>(
    program: &Arc<Program>,
    op: &Op,
    pc: usize,
    st: &mut VmState<Val<R>>,
    rt: &mut R,
) -> Result<Flow<Val<R>>, VmError<Err<R>>> {
    let rt_err = VmError::Runtime;
    let no_call = |_| Err(VmError::Internal("frame call where a value is needed"));
    match *op {
        Op::DefineText { info, text: t } => {
            let d = program.tables.defines.get(info as usize).ok_or(VmError::Internal("bad define"))?;
            let mut backups = Vec::with_capacity(d.names.len());
            for &name in &d.names {
                backups.push(rt.lookup(name).map_err(rt_err)?);
            }
            let value = rt.text_value(Some(program.text_str(t)));
            rt.define(&d.names, value, Visibility::Local).map_err(rt_err)?;
            st.unwind.push(Unwind::Define { backups });
        }
        Op::ContentTranslate { expr, esc, end } => {
            let value = eval_or_leave_rare!(st, rt, pc, expr, false, no_call);
            if !rt.is_default(&value) {
                let value = rt.translate(Translation::Content(value)).map_err(rt_err)?;
                rt.emit(value, esc, Stage::Content, &mut st.out).map_err(rt_err)?;
                return Ok(Flow::Jump(end as usize));
            }
        }
        Op::PopSlots { info } => {
            let names = program.tables.slot_sets.get(info as usize).ok_or(VmError::Internal("bad slot set"))?;
            let slots = names.iter().map(|n| rt.pop_slot(n)).collect();
            if let Some(extra) = st.active_extra() {
                extra.slots = slots;
            }
        }
        Op::DefineSlot { slot, end } => {
            let Some(frame) = st.frames.last() else { return Err(VmError::Internal("no frame")) };
            if let Some(Some(fill)) = frame.slots().get(slot as usize) {
                let fill = rt.slot_call(fill, &mut st.out).map_err(rt_err)?;
                let Some(fill) = fill else {
                    return Ok(Flow::Jump(end as usize));
                };
                let scope = if fill.program.shares_scope(fill.entry)
                    && rt.may_share_scope()
                    && let Some(frame) = st.frames.last()
                {
                    rt.clone_value(&frame.scope)
                } else {
                    rt.copy_scope().map_err(rt_err)?
                };
                let call = Call { program: fill.program, code: fill.code, scope };
                return Ok(Flow::Leave(Action::Push(Pushed {
                    call,
                    entry: fill.entry,
                    cost: 1,
                    return_pc: end,
                    on_return: OnReturn::Nothing,
                    kind: Kind::Fill,
                    slots: fill.slots,
                    fill: Some((fill.i18n, fill.helpers, fill.names)),
                    reset_token: false,
                })));
            }
        }
        Op::FillSlot { info } => {
            let f = program.tables.fills.get(info as usize).ok_or(VmError::Internal("bad fill"))?;
            let Some(frame) = st.frames.last() else { return Err(VmError::Internal("no frame")) };
            let fill = Fill {
                program: Arc::clone(program),
                code: rt.clone_value(&frame.code),
                entry: f.entry,
                i18n: copy_i18n(frame.i18n(&st.no_i18n), rt),
                slots: frame.slots().iter().map(|s| s.as_ref().map(|v| rt.clone_value(v))).collect(),
                // A fill defined in a slot body belongs to the same render function as the body
                // (also one a foreign macro called: `VmState::with_helpers`).
                helpers: if frame.kind == Kind::Fill || helpers_of(frame).is_some() {
                    fill_helpers(frame, rt)
                } else {
                    None
                },
                names: None,
            };
            rt.fill_slot(&f.name, fill, f.extend).map_err(rt_err)?;
        }
        Op::UseMacro { expr } => {
            let value = eval_or_leave_rare!(st, rt, pc, expr, false, no_call);
            let shadowed = rt.before_macro().map_err(rt_err)?;
            match rt.macro_call(value, &mut st.out).map_err(rt_err)? {
                MacroStep::Frame { call, entry, cost } => {
                    if let Some(caller) = st.frames.last_mut() {
                        caller.shadowed = shadowed;
                    }
                    let pushed = Pushed::call(call, entry, cost, pc as u32 + 1, OnReturn::Update);
                    return Ok(Flow::Leave(Action::Push(pushed)));
                }
                MacroStep::Done => {
                    rt.after_macro(shadowed).map_err(rt_err)?;
                }
            }
        }
        Op::CallMacro { entry } => {
            let Some(frame) = st.frames.last() else { return Err(VmError::Internal("no frame")) };
            let code = rt.clone_value(&frame.code);
            let scope = if program.shares_scope(entry) && rt.may_share_scope() {
                rt.clone_value(&frame.scope)
            } else {
                rt.copy_scope().map_err(rt_err)?
            };
            let call = Call { program: Arc::clone(program), code, scope };
            let shadowed = rt.before_macro().map_err(rt_err)?;
            if let Some(caller) = st.frames.last_mut() {
                caller.shadowed = shadowed;
            }
            let mut pushed = Pushed::call(call, entry, 1, pc as u32 + 1, OnReturn::Update);
            pushed.reset_token = true;
            return Ok(Flow::Leave(Action::Push(pushed)));
        }
        Op::I18nSet { key, value } => {
            let name = program.tables.strings.get(value as usize).ok_or(VmError::Internal("bad i18n name"))?;
            if st.frames.last().is_some_and(|f| f.kind == Kind::Fill) {
                st.keep_helpers(rt);
            }
            let Some(extra) = st.active_extra() else { return Err(VmError::Internal("no frame")) };
            let i18n = &mut extra.i18n;
            let backup = match key {
                I18nKey::Domain => Backup::Domain(i18n.domain.replace(Arc::clone(name))),
                I18nKey::Context => Backup::Context(i18n.context.replace(Arc::clone(name))),
            };
            i18n_changed(st, rt).map_err(rt_err)?;
            st.unwind.push(Unwind::I18n(backup));
        }
        Op::Target { expr } => {
            let value = eval_or_leave_rare!(st, rt, pc, expr, false, no_call);
            if st.frames.last().is_some_and(|f| f.kind == Kind::Fill) {
                st.keep_helpers(rt);
            }
            let Some(extra) = st.active_extra() else { return Err(VmError::Internal("no frame")) };
            let i18n = &mut extra.i18n;
            let backup = i18n.target_language.replace(value);
            i18n_changed(st, rt).map_err(rt_err)?;
            st.unwind.push(Unwind::I18n(Backup::Target(backup)));
        }
        Op::I18nRestore => {
            let Some(Unwind::I18n(backup)) = st.unwind.pop() else {
                return Err(VmError::Internal("i18n_restore without its setting"));
            };
            let Some(extra) = st.active_extra() else { return Err(VmError::Internal("no frame")) };
            let i18n = &mut extra.i18n;
            match backup {
                Backup::Domain(d) => i18n.domain = d,
                Backup::Context(c) => i18n.context = c,
                Backup::Target(t) => i18n.target_language = t,
            }
            i18n_changed(st, rt).map_err(rt_err)?;
        }
        Op::TranslateBegin { info } => {
            let t = program.tables.translates.get(info as usize).ok_or(VmError::Internal("bad translation"))?;
            st.unwind.push(Unwind::Translate {
                mark: st.out.mark(),
                translation: Box::new(OpenTranslation {
                    program: Arc::clone(program),
                    info,
                    names: vec![NameValue::Text(Wtf8Buf::default()); t.names.len()],
                }),
            });
        }
        Op::TranslateEnd { info } => {
            let t = program.tables.translates.get(info as usize).ok_or(VmError::Internal("bad translation"))?;
            let Some(Unwind::Translate { mark, translation }) = st.unwind.pop() else {
                return Err(VmError::Internal("translate_end without its translation"));
            };
            let content = st.take_text(mark)?;
            let default = content.normalize_space();
            let msgid = match t.msgid {
                Some(m) => Msgid::Source(program.text_str(m)),
                // `if msgid:` around the call.
                None if default.is_empty() => return Ok(Flow::Next),
                None => Msgid::Stream(&default),
            };
            let mapping = (!t.names.is_empty())
                .then(|| t.names.iter().map(|n| program.text_str(*n)).zip(translation.names).collect::<Vec<_>>());
            let value = rt.translate(Translation::Block { msgid, mapping, default: &default }).map_err(rt_err)?;
            rt.emit(value, Escape::Structure, Stage::Append, &mut st.out).map_err(rt_err)?;
        }
        Op::NameBegin { info } => {
            st.unwind.push(Unwind::Name { mark: st.out.mark(), program: Arc::clone(program), info });
        }
        Op::NameEnd { info } => {
            let n = program.tables.names.get(info as usize).ok_or(VmError::Internal("bad name"))?;
            let Some(Unwind::Name { mark, .. }) = st.unwind.pop() else {
                return Err(VmError::Internal("name_end without its name"));
            };
            let content = st.take_text(mark)?;
            set_name(&mut st.unwind, program, n, NameValue::Text(content));
            st.out.push(b"${");
            st.out.push(text(program, n.name)?);
            st.out.push(b"}");
        }
        Op::TrValue { info } => {
            let v = program.tables.tr_values.get(info as usize).ok_or(VmError::Internal("bad value"))?;
            let value = match *v {
                TrValue::Static(t) => rt.text_value(Some(program.text_str(t))),
                TrValue::Subst { expr, esc, default } => {
                    let value = eval_or_leave_rare!(st, rt, pc, expr, false, no_call);
                    let default = default.map(|d| program.text_str(d));
                    rt.quote_value(value, esc, default).map_err(rt_err)?
                }
                TrValue::Boolean { expr, name, default } => {
                    let value = eval_or_leave_rare!(st, rt, pc, expr, false, no_call);
                    if rt.is_default(&value) {
                        rt.text_value(default.map(|d| program.text_str(d)))
                    } else if rt.truthy(&value).map_err(rt_err)? {
                        rt.text_value(Some(program.text_str(name)))
                    } else {
                        rt.text_value(None)
                    }
                }
                TrValue::Lone { expr, esc, boolean } => {
                    let value = eval_or_leave_rare!(st, rt, pc, expr, false, no_call);
                    let boolean_false = |rt: &mut R, v: &Val<R>| -> Result<bool, VmError<Err<R>>> {
                        Ok(boolean.is_some() && !rt.truthy(v).map_err(VmError::Runtime)?)
                    };
                    if boolean_false(rt, &value)? {
                        rt.text_value(None)
                    } else {
                        let quoted = rt.quote_value(value, esc, None).map_err(rt_err)?;
                        if boolean_false(rt, &quoted)? {
                            rt.text_value(None)
                        } else {
                            let converted = rt.convert_value(quoted).map_err(rt_err)?;
                            match boolean {
                                Some(name) if rt.truthy(&converted).map_err(rt_err)? => {
                                    rt.text_value(Some(program.text_str(name)))
                                }
                                _ => converted,
                            }
                        }
                    }
                }
                TrValue::Part { expr, esc } => {
                    let value = eval_or_leave_rare!(st, rt, pc, expr, false, no_call);
                    rt.quote_value(value, esc, None).map_err(rt_err)?
                }
            };
            st.unwind.push(Unwind::Value(value));
        }
        Op::CaptureBegin => st.unwind.push(Unwind::Capture(st.out.mark())),
        Op::CaptureEnd { boolean } => {
            let Some(Unwind::Capture(mark)) = st.unwind.pop() else {
                return Err(VmError::Internal("capture_end without its capture"));
            };
            let content = st.take_text(mark)?;
            let value = match boolean {
                Some(name) if !content.is_empty() => rt.text_value(Some(program.text_str(name))),
                Some(_) => rt.text_value(None),
                None => rt.stream_value(&content),
            };
            st.unwind.push(Unwind::Value(value));
        }
        Op::AttrTranslate { info, cached } => {
            let t = program.tables.attr_translates.get(info as usize).ok_or(VmError::Internal("bad attribute"))?;
            let a = program.tables.attrs.get(t.attr as usize).ok_or(VmError::Internal("bad attribute"))?;
            let Some(Unwind::Value(value)) = st.unwind.pop() else {
                return Err(VmError::Internal("attr_translate without its value"));
            };
            let msgid = t.msgid.map(|m| program.text_str(m));
            let value = rt.translate(Translation::Attr { msgid, value }).map_err(rt_err)?;
            write_attr(program, st, rt, a, value, Stage::Format, cached)?;
        }
        Op::InterpTranslate { info, cached } => {
            let t = program.tables.interp_translates.get(info as usize).ok_or(VmError::Internal("bad translation"))?;
            let at = st.unwind.len().checked_sub(t.keys.len()).ok_or(VmError::Internal("missing values"))?;
            let mut values = Vec::with_capacity(t.keys.len());
            for entry in st.unwind.drain(at..) {
                let Unwind::Value(v) = entry else { return Err(VmError::Internal("missing value")) };
                values.push(v);
            }
            let mapping =
                t.mapping.then(|| t.keys.iter().map(|k| program.text_str(*k)).zip(values).collect::<Vec<_>>());
            let msgid = program.text_str(t.msgid);
            let value = rt.translate(Translation::Interp { msgid, mapping }).map_err(rt_err)?;
            match t.attr {
                Some(attr) => {
                    let a = program.tables.attrs.get(attr as usize).ok_or(VmError::Internal("bad attribute"))?;
                    let value = rt.convert_value(value).map_err(rt_err)?;
                    write_attr(program, st, rt, a, value, Stage::Format, cached)?;
                }
                None => {
                    rt.emit(value, Escape::Structure, Stage::Content, &mut st.out).map_err(rt_err)?;
                }
            }
        }
        _ => return Err(VmError::Internal("not a rare instruction")),
    }
    Ok(Flow::Next)
}

/// The helpers' settings of a fill defined in slot body `frame`: the body's (see
/// [`super::state::Extra::helpers`]).
#[cold]
fn fill_helpers<R: Runtime>(frame: &Frame<Val<R>>, rt: &mut R) -> Option<Box<I18n<Val<R>>>> {
    let extra = frame.extra.as_ref()?;
    let helpers = extra.helpers.as_deref().unwrap_or(&extra.i18n);
    Some(Box::new(copy_i18n(helpers, rt)))
}

/// A translated attribute's value: `if value is not None [and name not in chain(...)]:
/// __append(prefix + '%s' % value + suffix)`.
fn write_attr<R: Runtime>(
    program: &Program,
    st: &mut VmState<Val<R>>,
    rt: &mut R,
    a: &AttrInfo,
    value: Val<R>,
    stage: Stage,
    cached: u32,
) -> Result<(), VmError<Err<R>>> {
    let mark = st.out.mark();
    st.out.push(text(program, a.prefix)?);
    if rt.emit(value, Escape::Structure, stage, &mut st.out).map_err(VmError::Runtime)? == Emitted::Nothing
        || filtered(program, st, rt, program.text_str(a.name), a.filters, cached)?
    {
        st.out.truncate(mark);
    } else {
        st.out.push(text(program, a.suffix)?);
    }
    Ok(())
}
