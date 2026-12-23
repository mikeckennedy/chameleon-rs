// The state follows the locals of the functions Chameleon's src/chameleon/compiler.py generates
// (`__fallback`, `__index`, `__slot_*`, `__i18n_domain`, ..., and the closures `visit_Macro` and
// `visit_FillSlot` make), modified: explicit frames and an unwind stack, so a render can suspend.

//! A render's state: its frames, the unwind stack and the output.

use std::sync::Arc;

use super::ops::{NameId, TextRef};
use super::program::{MAIN_ENTRY, Program};
use super::runtime::{Countdown, I18n, NameValue, Runtime, copy_i18n};
use crate::expr::ExprId;
use crate::output::{Mark, Output};
use crate::surrogates::Wtf8Buf;

/// Spare `extra` boxes a render keeps (see [`VmState::extra`]).
const SPARE_EXTRAS: usize = 16;

/// Per-render state: frames, the unwind stack and the output. Holds only runtime values, so a
/// suspended render can be stored and resumed.
#[derive(Debug)]
pub struct VmState<V> {
    pub(super) frames: Vec<Frame<V>>,
    pub(super) unwind: Vec<Unwind<V>>,
    pub(super) resume: Option<V>,
    /// The active frame's last two evaluated expressions (see [`super::ErrorSite::unpack`]).
    pub(super) recent: u64,
    pub(super) suspended: bool,
    /// The last frame serial handed out.
    pub(super) serials: u64,
    /// The runtime's nesting budget, once asked for.
    pub(super) budget: Option<usize>,
    /// The runtime was last given a slot body's helpers' settings (see `activate` in
    /// `run.rs`).
    pub(super) helpers_on: bool,
    /// A frame of the render has had helpers' settings of its own (see [`Extra::helpers`]):
    /// until then, activating a frame does not look for them.
    pub(super) helpers_any: bool,
    /// No i18n settings (what a frame without `extra` has).
    pub(super) no_i18n: I18n<V>,
    /// Boxes of popped frames' `extra`, for reuse (an allocation and a free per macro call
    /// cost more than the rest of the call on macOS's allocator).
    pub(super) spare: Vec<Box<Extra<V>>>,
    pub out: Output,
}

impl<V> VmState<V> {
    /// A render of `program`'s main function with `scope`, no i18n domain or context, and
    /// `target_language` (the render's keyword, Chameleon's `render(target_language=...)`).
    #[must_use]
    pub fn new(program: Arc<Program>, code: V, scope: V, target_language: Option<V>) -> Self {
        let i18n = I18n { domain: None, context: None, target_language };
        Self::at(program, MAIN_ENTRY, code, scope, i18n, Vec::new())
    }

    /// A render that starts at `entry` (a macro's `include`, or a slot body, called from
    /// outside) with the given i18n settings and, for a slot body, the slots its function
    /// resolved.
    #[must_use]
    pub fn at(program: Arc<Program>, entry: u32, code: V, scope: V, i18n: I18n<V>, slots: Vec<Option<V>>) -> Self {
        // Headroom over the last size: escaping reserves a little ahead, and a render that
        // just fills the buffer must not double it (and copy everything) at its last write.
        let hint = program.capacity_hint();
        let out = Output::with_capacity(if hint == 0 { 0 } else { hint + hint / 8 + 64 });
        let frame = Frame {
            program,
            pc: entry,
            code,
            scope,
            kind: Kind::Render,
            on_return: OnReturn::Nothing,
            unwind_base: 0,
            recent: 0,
            fallback: Mark::default(),
            serial: 1,
            pending_update: false,
            shadowed: None,
            depth: 0,
            extra: (!is_plain(&i18n) || !slots.is_empty()).then(|| Box::new(Extra { slots, ..Extra::new(i18n) })),
        };
        Self {
            frames: vec![frame],
            unwind: Vec::new(),
            resume: None,
            recent: 0,
            suspended: false,
            serials: 1,
            budget: None,
            helpers_on: false,
            helpers_any: false,
            no_i18n: I18n::none(),
            spare: Vec::new(),
            out,
        }
    }

    /// For a slot body called from outside ([`VmState::at`]): the i18n settings its conversion
    /// helpers use (see [`Extra::helpers`]).
    #[must_use]
    pub fn with_helpers(mut self, helpers: I18n<V>) -> Self {
        if let Some(frame) = self.frames.first_mut() {
            let extra = frame.extra.get_or_insert_with(|| Box::new(Extra::new(I18n::none())));
            extra.helpers = Some(Box::new(helpers));
            self.helpers_any = true;
        }
        self
    }

    /// Supplies the awaited value of the expression the render suspended on. An error if
    /// the render is not suspended.
    pub fn resume_with<E>(&mut self, value: V) -> Result<(), VmError<E>> {
        if !self.suspended {
            return Err(VmError::Internal("resume_with on a render that is not suspended"));
        }
        self.suspended = false;
        self.resume = Some(value);
        Ok(())
    }

    /// Calls `f` on every runtime value the state holds (for the `__traverse__` of a Python
    /// object that holds a suspended render).
    pub fn for_each_value(&self, mut f: impl FnMut(&V)) {
        for frame in &self.frames {
            if let Some(shadowed) = &frame.shadowed {
                f(shadowed);
            }
            f(&frame.code);
            f(&frame.scope);
            if let Some(extra) = &frame.extra {
                if let Some(t) = &extra.i18n.target_language {
                    f(t);
                }
                if let Some(t) = extra.helpers.as_ref().and_then(|h| h.target_language.as_ref()) {
                    f(t);
                }
                extra.slots.iter().flatten().for_each(&mut f);
                extra.names.iter().for_each(&mut f);
            }
        }
        for entry in &self.unwind {
            match entry {
                Unwind::Loop { iterator, index, backups } => {
                    f(iterator);
                    if let Countdown::Value(v) = index {
                        f(v);
                    }
                    backups.iter().flatten().for_each(&mut f);
                }
                Unwind::Define { backups } => backups.iter().flatten().for_each(&mut f),
                Unwind::Value(v) | Unwind::Switch(Some(v)) | Unwind::I18n(Backup::Target(Some(v))) => f(v),
                Unwind::Omit(_)
                | Unwind::Switch(None)
                | Unwind::Attr { .. }
                | Unwind::Try { .. }
                | Unwind::I18n(_)
                | Unwind::Translate { .. }
                | Unwind::Name { .. }
                | Unwind::Capture(_) => {}
            }
        }
        if let Some(v) = &self.resume {
            f(v);
        }
    }

    /// Whether output written now is final: no `tal:on-error` body (which may truncate it),
    /// translation or `i18n:name` stream, capture or boolean attribute (which take it back
    /// as text) is open in any frame. A placeholder written then stays in the output, in
    /// place, until the render ends.
    #[must_use]
    pub fn can_defer(&self) -> bool {
        !self.unwind.iter().any(|e| {
            matches!(
                e,
                Unwind::Try { .. }
                    | Unwind::Translate { .. }
                    | Unwind::Name { .. }
                    | Unwind::Capture(_)
                    | Unwind::Attr { .. }
            )
        })
    }

    /// Makes `expr` the active frame's last evaluated expression, where an error happened (see
    /// [`super::ErrorSite`]): one store.
    #[inline(always)]
    #[allow(clippy::inline_always)] // once per expression evaluated
    pub(super) fn note_evaluated(&mut self, expr: ExprId) {
        self.recent = (self.recent << 32) | u64::from(expr.0.wrapping_add(1));
    }

    /// Entries on the unwind stack (for tests and debugging).
    #[must_use]
    pub fn unwind_depth(&self) -> usize {
        self.unwind.len()
    }

    /// Frames on the stack (for tests and debugging).
    #[must_use]
    pub fn frame_depth(&self) -> usize {
        self.frames.len()
    }

    /// Pops the top frame, dropping whatever it left on the unwind stack.
    pub(crate) fn pop_frame(&mut self) {
        if let Some(mut frame) = self.frames.pop() {
            self.unwind.truncate(frame.unwind_base);
            if let Some(mut extra) = frame.extra.take()
                && self.spare.len() < SPARE_EXTRAS
            {
                extra.clear();
                self.spare.push(extra);
            }
        }
    }

    /// The active frame's `extra`, created (from a spare box when there is one) if it has
    /// none.
    pub(crate) fn active_extra(&mut self) -> Option<&mut Extra<V>> {
        let frame = self.frames.last_mut()?;
        if frame.extra.is_none() {
            let extra = match self.spare.pop() {
                Some(mut extra) => {
                    *extra = Extra::new(I18n::none());
                    extra
                }
                None => Box::new(Extra::new(I18n::none())),
            };
            frame.extra = Some(extra);
        }
        frame.extra.as_deref_mut()
    }

    /// A translation stream's (or capture's) text: removed from the output after `mark`. The
    /// active frame's fallback mark, if it pointed into the stream, moves to its start: the
    /// stream's text is gone. (Chameleon's register then indexes the inner stream's items in
    /// the outer stream, which is not reproduced: see `docs/architecture.md`.)
    pub(crate) fn take_text<E>(&mut self, mark: Mark) -> Result<Wtf8Buf, VmError<E>> {
        if let Some(frame) = self.frames.last_mut()
            && frame.fallback > mark
        {
            frame.fallback = mark;
        }
        let bytes = self.out.take_since(mark);
        // Lone surrogates (written with `surrogatepass`) stay as they are, for the runtime.
        Wtf8Buf::from_bytes(bytes).ok_or(VmError::Internal("translation stream is not UTF-8"))
    }

    /// A box for a frame's `extra`, reused when one is spare.
    pub(crate) fn extra(
        &mut self,
        i18n: I18n<V>,
        slots: Vec<Option<V>>,
        helpers: Option<Box<I18n<V>>>,
    ) -> Box<Extra<V>> {
        if helpers.is_some() {
            self.helpers_any = true;
        }
        match self.spare.pop() {
            Some(mut extra) => {
                // Field by field: an empty `slots` keeps the spare box's allocation.
                extra.i18n = i18n;
                if slots.is_empty() {
                    extra.slots.clear();
                } else {
                    extra.slots = slots;
                }
                extra.helpers = helpers;
                extra
            }
            None => Box::new(Extra { i18n, slots, helpers, names: None }),
        }
    }

    /// The active frame, a slot body (the caller checks), is about to change its own i18n
    /// settings: its conversion helpers keep the ones it has (see [`Extra::helpers`]).
    #[cold]
    pub(crate) fn keep_helpers<R: Runtime<Value = V>>(&mut self, rt: &mut R) {
        let Some(frame) = self.frames.last_mut() else { return };
        if let Some(extra) = &mut frame.extra
            && extra.helpers.is_none()
        {
            extra.helpers = Some(Box::new(copy_i18n(&extra.i18n, rt)));
            self.helpers_any = true;
        }
    }

    pub(crate) fn frame_base(&self) -> usize {
        self.frames.last().map_or(0, |f| f.unwind_base)
    }

    pub(crate) fn next_serial(&mut self) -> u64 {
        self.serials += 1;
        self.serials
    }
}

#[derive(Debug, thiserror::Error)]
pub enum VmError<E> {
    /// An error the runtime raised (or [`super::Errors::recursion_error`]), not caught by any
    /// `tal:on-error`.
    #[error("runtime error")]
    Runtime(#[source] E),
    #[error("internal error: {0}")]
    Internal(&'static str),
}

#[derive(Debug)]
pub(crate) struct Frame<V> {
    pub(crate) program: Arc<Program>,
    pub(crate) pc: u32,
    pub(crate) code: V,
    pub(crate) scope: V,
    pub(crate) kind: Kind,
    pub(crate) on_return: OnReturn,
    /// Height of the unwind stack when the frame was entered; its own entries lie above.
    pub(crate) unwind_base: usize,
    /// The frame's recent expressions while another frame is active (see [`super::ErrorSite`]).
    pub(crate) recent: u64,
    /// Where `tal:on-error` truncates the output: the mark of the last [`super::Op::Try`] this
    /// frame entered (one register per frame, like Chameleon's `__fallback` local, so an
    /// outer handler truncates to an inner handler's mark once the inner one has started).
    pub(crate) fallback: Mark,
    pub(crate) serial: u64,
    /// The caller still has to run `econtext.update(rcontext)` (set when a macro returns).
    pub(crate) pending_update: bool,
    /// [`super::Macros::before_macro`]'s record for the macro call in progress.
    pub(crate) shadowed: Option<V>,
    /// How deep the frame nests, in [`super::MacroStep::Frame`]'s `cost` units.
    pub(crate) depth: usize,
    /// What macros, slots and translation need, boxed so a plain frame (a native partial's)
    /// stays small: `None` is no i18n settings and no slots.
    pub(crate) extra: Option<Box<Extra<V>>>,
}

impl<V> Frame<V> {
    /// The frame's i18n settings (`no_i18n` when it has no `extra`).
    pub(crate) fn i18n<'a>(&'a self, no_i18n: &'a I18n<V>) -> &'a I18n<V> {
        self.extra.as_ref().map_or(no_i18n, |e| &e.i18n)
    }

    pub(crate) fn slots(&self) -> &[Option<V>] {
        self.extra.as_ref().map_or(&[], |e| &e.slots)
    }
}

/// A slot body's helpers' settings, when they may differ from its own (see [`Extra::helpers`]).
pub(crate) fn helpers_of<V>(frame: &Frame<V>) -> Option<&I18n<V>> {
    frame.extra.as_ref().and_then(|e| e.helpers.as_deref())
}

/// What kind of function a frame runs.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Kind {
    /// The main render function or a macro: Chameleon wraps each in a handler that records
    /// errors in `rcontext['__error__']`.
    Render,
    /// A native partial's render function: recorded like [`Kind::Render`], and the end of a
    /// render of its own (see [`super::Eval::partial_entered`]).
    Partial,
    /// A slot body: a closure without such a handler.
    Fill,
}

/// What a frame does for its caller when it returns.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum OnReturn {
    Nothing,
    /// Write the caller's text (an attribute's closing quote).
    Text(TextRef),
    /// `econtext.update(rcontext)` in the caller (after a macro call).
    Update,
}

/// A frame's less common state.
#[derive(Debug)]
pub(crate) struct Extra<V> {
    pub(crate) i18n: I18n<V>,
    /// The fills the function resolved when it started (`__slot_*` locals), by slot index; a
    /// slot body sees those of the function it belongs to.
    pub(crate) slots: Vec<Option<V>>,
    /// For a slot body: the i18n settings its conversion helpers use, when they may differ
    /// from its own. Chameleon's `__convert` and `__quote` are closures of the render function
    /// (main or macro) the body belongs to, so a value they translate gets that function's
    /// settings, while the body's inline conversion and its `translate` calls use the body's
    /// own (which its `i18n:domain`, `i18n:context` and `i18n:target` change). The body starts
    /// with that function's settings, which cannot change while it runs (the function is
    /// suspended in the call that runs the body), so this is `None` until the body changes its
    /// own ([`VmState::keep_helpers`]), or set from the fill for a fill defined in a slot body.
    pub(crate) helpers: Option<Box<I18n<V>>>,
    /// For a slot body: its fill's [`super::Fill::names`].
    pub(crate) names: Option<V>,
}

impl<V> Extra<V> {
    pub(crate) fn new(i18n: I18n<V>) -> Self {
        Self { i18n, slots: Vec::new(), helpers: None, names: None }
    }

    /// Drops the values it holds (it goes back to the spare boxes).
    pub(crate) fn clear(&mut self) {
        self.i18n = I18n::none();
        self.slots.clear();
        self.helpers = None;
        self.names = None;
    }
}

/// Whether i18n settings are all unset.
pub(crate) fn is_plain<V>(i18n: &I18n<V>) -> bool {
    i18n.domain.is_none() && i18n.context.is_none() && i18n.target_language.is_none()
}

/// An entry of the unwind stack, which holds everything the frames have entered and must
/// leave.
#[derive(Debug)]
pub(crate) enum Unwind<V> {
    Loop {
        iterator: V,
        index: Countdown<V>,
        backups: Vec<Option<V>>,
    },
    /// A local `tal:define` assignment's backups.
    Define {
        backups: Vec<Option<V>>,
    },
    /// Whether a `tal:omit-tag` expression was true.
    Omit(bool),
    /// A cached value (a start tag's `tal:attributes` dictionary, a translation's value).
    Value(V),
    /// A `tal:switch` value; `None` once a case matched (Chameleon's `CANCEL` marker).
    Switch(Option<V>),
    /// A boolean or filtered attribute being written: where it started, where its value
    /// starts.
    Attr {
        start: Mark,
        value: Mark,
    },
    /// A `tal:on-error` body: where its handler starts and the name it binds.
    Try {
        handler: u32,
        name: NameId,
    },
    /// An i18n setting's previous value.
    I18n(Backup<V>),
    /// An `i18n:translate` stream and where it starts.
    Translate {
        mark: Mark,
        /// Boxed so the unwind stack's entries, which are moved on every push, stay small.
        translation: Box<OpenTranslation>,
    },
    /// An `i18n:name` stream: where it starts, and which name of which program.
    Name {
        mark: Mark,
        program: Arc<Program>,
        info: u32,
    },
    /// Output captured as a value (a translated attribute's interpolation).
    Capture(Mark),
}

/// An open `i18n:translate`: which translation of which program, and its names' values so far.
#[derive(Debug)]
pub(crate) struct OpenTranslation {
    pub(crate) program: Arc<Program>,
    pub(crate) info: u32,
    pub(crate) names: Vec<NameValue>,
}

#[derive(Debug)]
pub(crate) enum Backup<V> {
    Domain(Option<Arc<str>>),
    Context(Option<Arc<str>>),
    Target(Option<V>),
}

#[cfg(test)]
mod tests {
    #[test]
    fn unwind_entries_stay_small() {
        assert_eq!(std::mem::size_of::<super::Unwind<u64>>(), 48);
    }
}
