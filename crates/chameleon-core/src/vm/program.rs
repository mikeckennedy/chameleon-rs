//! A compiled template: its instructions, static text, names and macros.

use std::sync::atomic::{AtomicUsize, Ordering};

use super::ops::{AttrKind, NameId, Op, Tables, TextRef, TrValue, Visibility};
use crate::expr::ExprId;

/// Largest initial output buffer a program asks for (1 MiB).
pub const MAX_CAPACITY_HINT: usize = 1 << 20;

/// Where a program's main render function starts.
pub(crate) const MAIN_ENTRY: u32 = 0;

/// A named entry point of a program: a `metal:define-macro`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct MacroEntry {
    /// The name as written.
    pub name: Box<str>,
    /// Chameleon's function name suffix (`render_<mangled>`): every character that is not a
    /// word character replaced by `_`.
    pub mangled: Box<str>,
    pub entry: u32,
}

/// An immutable compiled template. `Send + Sync`, shared through `Arc`.
#[derive(Debug)]
pub struct Program {
    pub(crate) ops: Vec<Op>,
    /// The static text arena, as written to the output: UTF-8, or WTF-8 (`surrogatepass`
    /// bytes) when the source had lone surrogates.
    pub(crate) text: Box<[u8]>,
    /// The arena as UTF-8 when it differs from `text` (lone surrogates still in their
    /// private-use block): what [`Program::text_str`] slices.
    text_utf8: Option<Box<str>>,
    /// The private-use block the source's lone surrogates were mapped to
    /// ([`crate::surrogates`]).
    surrogate_base: Option<u32>,
    pub(crate) names: Vec<Box<str>>,
    pub(crate) tables: Tables,
    pub(crate) macros: Vec<MacroEntry>,
    /// The entries (sorted) of the functions that may run with their caller's scope instead
    /// of a copy of it (see [`Program::mark_scope_sharing`]).
    shares_scope: Vec<u32>,
    /// See [`Program::record_size`].
    capacity: AtomicUsize,
}

impl Program {
    pub(crate) fn new(
        ops: Vec<Op>,
        text: Vec<u8>,
        names: Vec<Box<str>>,
        tables: Tables,
        macros: Vec<MacroEntry>,
    ) -> Self {
        Self {
            ops,
            text: text.into_boxed_slice(),
            text_utf8: None,
            surrogate_base: None,
            names,
            tables,
            macros,
            shares_scope: Vec::new(),
            capacity: AtomicUsize::new(0),
        }
    }

    /// Records that the source's lone surrogates were mapped to the private-use block at
    /// `base` ([`crate::surrogates`]): the output arena gets their `surrogatepass` bytes,
    /// while [`Program::text_str`] keeps the mapped text.
    pub fn set_surrogate_base(&mut self, base: u32) {
        self.surrogate_base = Some(base);
        let mut bytes = self.text.to_vec();
        if crate::surrogates::block_to_surrogates(&mut bytes, base) {
            let utf8 = std::mem::replace(&mut self.text, bytes.into_boxed_slice());
            self.text_utf8 = String::from_utf8(utf8.into_vec()).ok().map(String::into_boxed_str);
        }
    }

    /// Finds the functions (macros, slot bodies) that can run with their caller's scope itself
    /// instead of a copy of it (Chameleon's `econtext.copy()`), because nothing in them writes
    /// to it: no instruction does (`tal:define`, `tal:repeat`, `tal:on-error`, a code block, a
    /// macro call, a slot fill), and every expression only reads names. `expr_reads_only` must
    /// be false for an expression whose names are not known (`econtext` used as a value, a
    /// custom expression type).
    pub fn mark_scope_sharing(&mut self, expr_reads_only: impl Fn(ExprId) -> bool) {
        let mut sharing = Vec::new();
        let mut start = 0usize;
        let mut pure = true;
        for (pc, op) in self.ops.iter().enumerate() {
            if matches!(op, Op::End) {
                if pure && let Ok(entry) = u32::try_from(start) {
                    sharing.push(entry);
                }
                start = pc + 1;
                pure = true;
            } else if pure {
                pure = self.op_reads_only(op, &expr_reads_only);
            }
        }
        self.shares_scope = sharing;
    }

    fn op_reads_only(&self, op: &Op, expr_reads_only: &impl Fn(ExprId) -> bool) -> bool {
        match op {
            Op::Text(_)
            | Op::JumpIfOmitted { .. }
            | Op::PopOmit
            | Op::PopValues { .. }
            | Op::AttrStatic { .. }
            | Op::AttrBegin { .. }
            | Op::AttrEnd { .. }
            | Op::AttrDict { .. }
            | Op::PopSwitch
            | Op::PopSlots { .. }
            | Op::DefineSlot { .. }
            | Op::I18nSet { .. }
            | Op::I18nRestore
            | Op::TranslateBegin { .. }
            | Op::TranslateEnd { .. }
            | Op::NameBegin { .. }
            | Op::NameEnd { .. }
            | Op::CaptureBegin
            | Op::CaptureEnd { .. }
            | Op::AttrTranslate { .. }
            | Op::InterpTranslate { .. }
            | Op::End => true,
            Op::Emit { expr, .. }
            | Op::EmitIfTrue { expr, .. }
            | Op::Attr { expr, .. }
            | Op::Content { expr, .. }
            | Op::ContentTranslate { expr, .. }
            | Op::JumpIfNot { expr, .. }
            | Op::OmitTest { expr }
            | Op::CacheValue { expr }
            | Op::AttrLone { expr, .. }
            | Op::Switch { expr }
            | Op::CaseTest { expr, .. }
            | Op::CaseDefault { expr, .. }
            | Op::Target { expr } => expr_reads_only(*expr),
            Op::AttrValue { kind: AttrKind::Subst { expr, .. } | AttrKind::Boolean { expr }, .. } => {
                expr_reads_only(*expr)
            }
            Op::TrValue { info } => match self.tables.tr_values.get(*info as usize) {
                Some(TrValue::Static(_)) => true,
                Some(
                    TrValue::Subst { expr, .. }
                    | TrValue::Boolean { expr, .. }
                    | TrValue::Lone { expr, .. }
                    | TrValue::Part { expr, .. },
                ) => expr_reads_only(*expr),
                None => false,
            },
            Op::LoopStart { .. }
            | Op::LoopNext { .. }
            | Op::Define { .. }
            | Op::DefineText { .. }
            | Op::Undefine { .. }
            | Op::Try { .. }
            | Op::EndTry { .. }
            | Op::Exec { .. }
            | Op::FillSlot { .. }
            | Op::UseMacro { .. }
            | Op::CallMacro { .. } => false,
        }
    }

    /// The (mangled) slot names the program fills or resolves, possibly repeated.
    pub fn slot_names(&self) -> impl Iterator<Item = &str> {
        let fills = self.tables.fills.iter().map(|f| &*f.name);
        fills.chain(self.tables.slot_sets.iter().flatten().map(|s| &**s))
    }

    /// Whether the function at `entry` may run with its caller's scope (see
    /// [`Program::mark_scope_sharing`]).
    #[must_use]
    pub fn shares_scope(&self, entry: u32) -> bool {
        self.shares_scope.binary_search(&entry).is_ok()
    }

    /// The private-use block the source's lone surrogates were mapped to, if any.
    #[must_use]
    pub fn surrogate_base(&self) -> Option<u32> {
        self.surrogate_base
    }

    /// Whether the static text holds lone surrogates (`surrogatepass` bytes).
    #[must_use]
    pub fn has_surrogate_text(&self) -> bool {
        self.text_utf8.is_some()
    }

    #[must_use]
    pub fn ops(&self) -> &[Op] {
        &self.ops
    }

    /// Names the program assigns, indexed by [`NameId`].
    #[must_use]
    pub fn names(&self) -> &[Box<str>] {
        &self.names
    }

    /// The macros (`metal:define-macro`), in Chameleon's dictionary order. The main render
    /// function starts at instruction 0.
    #[must_use]
    pub fn macros(&self) -> &[MacroEntry] {
        &self.macros
    }

    /// A slice of the static text arena; `None` for a reference outside it (a compiler bug).
    #[must_use]
    pub fn text(&self, r: TextRef) -> Option<&[u8]> {
        let start = r.start as usize;
        self.text.get(start..start + r.len as usize)
    }

    /// [`Program::text`] as a `str` (the arena holds UTF-8 pieces of the template).
    #[must_use]
    pub fn text_str(&self, r: TextRef) -> &str {
        if let Some(utf8) = &self.text_utf8 {
            let start = r.start as usize;
            return utf8.get(start..start + r.len as usize).unwrap_or_default();
        }
        self.text(r).and_then(|b| std::str::from_utf8(b).ok()).unwrap_or_default()
    }

    #[must_use]
    pub fn capacity_hint(&self) -> usize {
        self.capacity.load(Ordering::Relaxed)
    }

    /// Records a render's output size for the next buffer's capacity: averaged with the
    /// previous hint and capped, so one huge render does not inflate every later allocation.
    pub fn record_size(&self, len: usize) {
        let old = self.capacity.load(Ordering::Relaxed);
        let hint = if old == 0 { len } else { old / 2 + len / 2 };
        self.capacity.store(hint.min(MAX_CAPACITY_HINT), Ordering::Relaxed);
    }

    /// A readable listing of the bytecode, for snapshots and debugging.
    #[must_use]
    #[allow(clippy::too_many_lines)] // one arm per instruction
    pub fn dump(&self) -> String {
        use std::fmt::Write;
        let text = |r: TextRef| format!("{:?}", String::from_utf8_lossy(self.text(r).unwrap_or_default()));
        let names =
            |ids: &[NameId]| ids.iter().map(|n| self.names.get(n.0 as usize).map_or("?", |n| &**n)).collect::<Vec<_>>();
        let mut out = String::new();
        for m in &self.macros {
            let _ = writeln!(out, "macro {:?} at {}", m.name, m.entry);
        }
        for (i, op) in self.ops.iter().enumerate() {
            let line = match op {
                Op::Text(r) => format!("text {}", text(*r)),
                Op::Emit { expr, esc, stage } => format!("emit e{} {esc:?} {stage:?}", expr.0),
                Op::EmitIfTrue { expr, esc, stage } => {
                    format!("emit_if_true e{} {esc:?} {stage:?}", expr.0)
                }
                Op::Attr { expr, esc, prefix, suffix } => {
                    format!("attr e{} {esc:?} {} {}", expr.0, text(*prefix), text(*suffix))
                }
                Op::Content { expr, esc, end } => format!("content e{} {esc:?} end={end}", expr.0),
                Op::ContentTranslate { expr, esc, end } => {
                    format!("content_translate e{} {esc:?} end={end}", expr.0)
                }
                Op::JumpIfNot { expr, target } => format!("jump_if_not e{} {target}", expr.0),
                Op::LoopStart { info, expr, next } => match self.tables.loops.get(*info as usize) {
                    Some(li) => {
                        let global = if li.visibility == Visibility::Global { " global" } else { "" };
                        format!(
                            "loop{global} {:?} in e{} ws={} next={next}",
                            names(&li.names),
                            expr.0,
                            text(li.whitespace)
                        )
                    }
                    None => format!("loop ? in e{} next={next}", expr.0),
                },
                Op::LoopNext { body, .. } => format!("loop_next body={body}"),
                Op::Define { info, expr } => match self.tables.defines.get(*info as usize) {
                    Some(d) => format!("define {:?} {:?} = e{}", d.visibility, names(&d.names), expr.0),
                    None => format!("define ? = e{}", expr.0),
                },
                Op::DefineText { info, text: t } => match self.tables.defines.get(*info as usize) {
                    Some(d) => format!("define_text {:?} = {}", names(&d.names), text(*t)),
                    None => format!("define_text ? = {}", text(*t)),
                },
                Op::Undefine { info } => {
                    format!("undefine {:?}", self.tables.defines.get(*info as usize).map(|d| names(&d.names)))
                }
                Op::OmitTest { expr } => format!("omit_test e{}", expr.0),
                Op::JumpIfOmitted { target } => format!("jump_if_omitted {target}"),
                Op::PopOmit => "pop_omit".to_owned(),
                Op::CacheValue { expr } => format!("cache e{}", expr.0),
                Op::PopValues { n } => format!("pop_values {n}"),
                Op::AttrStatic { info, .. } => format!("attr_static {}", self.attr_text(*info)),
                Op::AttrValue { info, kind, .. } => format!("attr_value {kind:?} {}", self.attr_text(*info)),
                Op::AttrLone { expr, esc, info, boolean, .. } => {
                    format!("attr_lone e{} {esc:?} boolean={boolean} {}", expr.0, self.attr_text(*info))
                }
                Op::AttrBegin { info } => format!("attr_begin {}", self.attr_text(*info)),
                Op::AttrEnd { boolean, .. } => format!("attr_end boolean={boolean}"),
                Op::AttrDict { index, .. } => format!("attr_dict {index}"),
                Op::Switch { expr } => format!("switch e{}", expr.0),
                Op::PopSwitch => "pop_switch".to_owned(),
                Op::CaseTest { expr, no_match, matched } => {
                    format!("case_test e{} no_match={no_match} matched={matched}", expr.0)
                }
                Op::CaseDefault { expr, no_match } => format!("case_default e{} no_match={no_match}", expr.0),
                Op::Try { handler, .. } => format!("try handler={handler}"),
                Op::EndTry { end } => format!("end_try {end}"),
                Op::Exec { expr } => format!("exec e{}", expr.0),
                Op::PopSlots { info } => format!("pop_slots {:?}", self.tables.slot_sets.get(*info as usize)),
                Op::DefineSlot { slot, end } => format!("define_slot {slot} end={end}"),
                Op::FillSlot { info } => match self.tables.fills.get(*info as usize) {
                    Some(f) => {
                        format!("fill_slot {:?} at {}{}", f.name, f.entry, if f.extend { " extend" } else { "" })
                    }
                    None => "fill_slot ?".to_owned(),
                },
                Op::UseMacro { expr } => format!("use_macro e{}", expr.0),
                Op::CallMacro { entry } => format!("call_macro {entry}"),
                Op::I18nSet { key, value } => {
                    format!("i18n_set {key:?} {:?}", self.tables.strings.get(*value as usize))
                }
                Op::Target { expr } => format!("target e{}", expr.0),
                Op::I18nRestore => "i18n_restore".to_owned(),
                Op::TranslateBegin { info } => format!("translate_begin {info}"),
                Op::TranslateEnd { info } => match self.tables.translates.get(*info as usize) {
                    Some(t) => format!(
                        "translate_end {info} msgid={:?} names={:?}",
                        t.msgid.map(|m| self.text_str(m)),
                        t.names.iter().map(|n| self.text_str(*n)).collect::<Vec<_>>()
                    ),
                    None => format!("translate_end {info}"),
                },
                Op::NameBegin { .. } => "name_begin".to_owned(),
                Op::NameEnd { info } => match self.tables.names.get(*info as usize) {
                    Some(n) => format!("name_end {:?} of {}", self.text_str(n.name), n.translate),
                    None => "name_end ?".to_owned(),
                },
                Op::TrValue { info } => format!("tr_value {:?}", self.tables.tr_values.get(*info as usize)),
                Op::CaptureBegin => "capture_begin".to_owned(),
                Op::CaptureEnd { boolean } => format!("capture_end boolean={:?}", boolean.map(|b| self.text_str(b))),
                Op::AttrTranslate { info, .. } => match self.tables.attr_translates.get(*info as usize) {
                    Some(t) => {
                        format!(
                            "attr_translate msgid={:?} {}",
                            t.msgid.map(|m| self.text_str(m)),
                            self.attr_text(t.attr)
                        )
                    }
                    None => "attr_translate ?".to_owned(),
                },
                Op::InterpTranslate { info, .. } => match self.tables.interp_translates.get(*info as usize) {
                    Some(t) => format!(
                        "interp_translate {} keys={:?} mapping={}{}",
                        text(t.msgid),
                        t.keys.iter().map(|k| self.text_str(*k)).collect::<Vec<_>>(),
                        t.mapping,
                        t.attr.map(|a| format!(" {}", self.attr_text(a))).unwrap_or_default()
                    ),
                    None => "interp_translate ?".to_owned(),
                },
                Op::End => "end".to_owned(),
            };
            let _ = writeln!(out, "{i:3} {line}");
        }
        out
    }

    fn attr_text(&self, info: u32) -> String {
        self.tables.attrs.get(info as usize).map_or_else(String::new, |a| {
            format!(
                "{:?}..{:?} default={:?}",
                self.text_str(a.prefix),
                self.text_str(a.suffix),
                a.default.map(|d| self.text_str(d))
            )
        })
    }
}
