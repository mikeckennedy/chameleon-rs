//! The program, its bytecode, and the VM that runs it.
//!
//! The VM is generic over a [`Runtime`] that owns values and their semantics (Python objects
//! in `chameleon-py`). All per-render state lives in [`VmState`], which holds only runtime
//! values, so a render can stop at any instruction and resume later: an instruction either
//! completes or leaves no trace, and a value delivered by [`VmState::resume_with`] takes the
//! place of the expression the instruction was evaluating.
//!
//! A program holds several functions, as Chameleon's generated module does: the main render
//! function, one per `metal:define-macro`, and one per `metal:fill-slot` body (a closure of
//! the function the slot was filled in, which writes to the stream it is called with, where
//! its slot is). Each runs in its own [`state::Frame`].

mod execute;
mod ops;
mod program;
mod run;
mod runtime;
mod state;

pub(crate) use ops::{
    AttrInfo, AttrTranslateInfo, DefineInfo, DictInfo, FillInfo, InterpTranslateInfo, LoopInfo, NameInfo, Tables,
    TrValue, TranslateInfo,
};
pub use ops::{AttrKind, I18nKey, NameId, Op, Stage, TextRef, Visibility};
pub use program::{MAX_CAPACITY_HINT, MacroEntry, Program};
pub use run::{Done, MAX_FRAMES, run, throw};
pub use runtime::{
    Active, Attrs, Call, Countdown, DEFAULT_FRAME_BUDGET, Emitted, ErrorSite, Errors, Eval, Fill, I18n, Loop, Loops,
    MacroStep, Macros, Msgid, NameValue, Names, Runtime, Step, Translate, Translation, Values,
};
pub use state::{VmError, VmState};
