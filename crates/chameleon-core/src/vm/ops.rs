// The instructions follow the nodes of Chameleon's src/chameleon/compiler.py (the `visit_*`
// methods each one's comment names), modified: bytecode instead of generated Python source.

//! The bytecode: instructions, the side tables they refer to, and what their fields mean.

use std::sync::Arc;

use crate::escape::Escape;
use crate::expr::ExprId;

/// A slice of a program's static text arena.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct TextRef {
    pub start: u32,
    pub len: u32,
}

/// Index into a program's name table (variables assigned by the program).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct NameId(pub u32);

/// How a value reaches the output (Chameleon converts in different steps for each).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Stage {
    /// `tal:content` / `tal:replace`: converted once and appended; a non-`str` result is an
    /// error (Chameleon's final `''.join`).
    Content,
    /// A whole interpolation (`attr="${x}"`, a text node that is just `${x}`): converted, then
    /// converted again without escaping (`emit_convert`).
    Lone,
    /// One part of a mixed interpolation: converted, then `%s`-formatted.
    Part,
    /// A whole interpolation that is a boolean attribute's value (the value is already known
    /// to be true): converted like [`Stage::Lone`], then tested. The runtime returns
    /// [`super::Emitted::True`] for a true result (the VM writes the attribute's name instead),
    /// writes a false one that is not `None` as text ([`super::Emitted::Value`]), and returns
    /// [`super::Emitted::Nothing`] for `None`.
    Bool,
    /// A translated attribute value: `'%s' % value` unless it is `None`, nothing converted (and
    /// nothing escaped, except as [`crate::Quote::Encoded`]).
    Format,
    /// `__append(value)` as is (a translation's result): a `str`, or the error Chameleon's
    /// final `''.join` raises.
    Append,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct LoopInfo {
    pub(crate) names: Vec<NameId>,
    pub(crate) whitespace: TextRef,
    /// A global loop (`tal:repeat="global x ..."`) also assigns each item in `rcontext`, takes
    /// no backups, and ends with a `NameError` (see [`super::Loops::missing_backup`]).
    pub(crate) visibility: Visibility,
}

/// Where a `tal:define` (or `tal:repeat`) binds its names.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Visibility {
    /// The local scope, restored when the element ends.
    Local,
    /// The local scope and `rcontext`, never restored.
    Global,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct DefineInfo {
    pub(crate) names: Vec<NameId>,
    pub(crate) visibility: Visibility,
}

/// A dynamic attribute: `prefix VALUE suffix`, its static value and its filters.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct AttrInfo {
    pub(crate) name: TextRef,
    pub(crate) prefix: TextRef,
    pub(crate) suffix: TextRef,
    /// What the `default` marker converts to (`None` drops the attribute).
    pub(crate) default: Option<TextRef>,
    /// What the `default` marker writes instead of `prefix default suffix`, for
    /// `Op::AttrValue`: a valueless or unquoted attribute (`checked`, `href=old`) as written.
    pub(crate) as_written: Option<TextRef>,
    /// `(start, len)` in [`Tables::filters`].
    pub(crate) filters: (u32, u32),
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct DictInfo {
    pub(crate) exclude: Vec<TextRef>,
    pub(crate) bool_names: Vec<TextRef>,
}

/// A `metal:fill-slot` registered before a macro call.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct FillInfo {
    /// The slot's name, mangled as Chameleon's `__slot_<name>` key mangles it.
    pub(crate) name: Arc<str>,
    /// Where the fill body's function starts.
    pub(crate) entry: u32,
    /// `metal:extend-macro`: added to the left of an existing slot stack.
    pub(crate) extend: bool,
}

/// An `i18n:translate` element.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct TranslateInfo {
    /// The explicit message id (`i18n:translate="msgid"`), else the content is the message id.
    pub(crate) msgid: Option<TextRef>,
    /// The `i18n:name`s inside, in order of appearance: the mapping's keys.
    pub(crate) names: Vec<TextRef>,
}

/// An `i18n:name`: its translation (index into [`Tables::translates`]) and its position in
/// that translation's names.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct NameInfo {
    pub(crate) translate: u32,
    pub(crate) index: u32,
    pub(crate) name: TextRef,
}

/// How [`Op::TrValue`] produces a value for a translation.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) enum TrValue {
    /// A static attribute value, as written.
    Static(TextRef),
    /// A `tal:attributes` value: `__quote(value, quote, entity, default, marker)`.
    Subst { expr: ExprId, esc: Escape, default: Option<TextRef> },
    /// A boolean `tal:attributes` value (`emit_bool`): the marker is the static value, a true
    /// value the attribute's name, anything else `None`.
    Boolean { expr: ExprId, name: TextRef, default: Option<TextRef> },
    /// A lone `${...}` in a translated attribute: quoted, then `emit_convert`; for a boolean
    /// attribute (`boolean` is its name) a false value or result is `None` and a true result
    /// the name.
    Lone { expr: ExprId, esc: Escape, boolean: Option<TextRef> },
    /// One `${name}` of an implicitly translated interpolation: quoted (`assign_text`), the
    /// mapping's value.
    Part { expr: ExprId, esc: Escape },
}

/// A translated attribute (`i18n:attributes`, implicit attribute translation):
/// `translate(msgid or value, default=value, ...)`, written with `%s` unless `None`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct AttrTranslateInfo {
    pub(crate) attr: u32,
    pub(crate) msgid: Option<TextRef>,
    pub(crate) esc: Escape,
}

/// An implicitly translated interpolation (`implicit_i18n_translate`, implicit attribute
/// translation): the message id with `${name}` for each expression, the mapping's keys (the
/// values are on the unwind stack), whether a mapping is passed at all (one constant node is
/// translated without one), and for an attribute its [`AttrInfo`].
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct InterpTranslateInfo {
    pub(crate) msgid: TextRef,
    pub(crate) keys: Vec<TextRef>,
    pub(crate) mapping: bool,
    pub(crate) attr: Option<u32>,
    /// The attribute's escaping.
    pub(crate) esc: Escape,
}

/// Side tables instructions refer to.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub(crate) struct Tables {
    pub(crate) loops: Vec<LoopInfo>,
    pub(crate) defines: Vec<DefineInfo>,
    pub(crate) attrs: Vec<AttrInfo>,
    pub(crate) dicts: Vec<DictInfo>,
    /// Dictionary indices (within the start tag) of each filtered attribute.
    pub(crate) filters: Vec<u32>,
    pub(crate) fills: Vec<FillInfo>,
    /// The (mangled) slot names each function resolves when it starts.
    pub(crate) slot_sets: Vec<Vec<Arc<str>>>,
    pub(crate) translates: Vec<TranslateInfo>,
    pub(crate) names: Vec<NameInfo>,
    pub(crate) tr_values: Vec<TrValue>,
    pub(crate) attr_translates: Vec<AttrTranslateInfo>,
    pub(crate) interp_translates: Vec<InterpTranslateInfo>,
    /// `i18n:domain` / `i18n:context` names.
    pub(crate) strings: Vec<Arc<str>>,
}

/// How [`Op::AttrValue`] converts its value.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum AttrKind {
    /// `tal:attributes="name expr"`: the default marker means the static value; `None`
    /// drops the attribute; anything else is converted and escaped.
    Subst { expr: ExprId, esc: Escape },
    /// A boolean attribute (`emit_bool`): the marker means the static value, a true value
    /// the attribute's name, a false one drops it.
    Boolean { expr: ExprId },
}

/// Which i18n setting [`Op::I18nSet`] changes.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum I18nKey {
    /// `i18n:domain` (`__i18n_domain`).
    Domain,
    /// `i18n:context` (`__i18n_context`).
    Context,
}

/// One instruction. Jump targets are instruction indices within the same program.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Op {
    /// Static text, pre-joined at compile time.
    Text(TextRef),
    /// Evaluate, convert and write a value (`${...}`, attribute value parts).
    Emit {
        expr: ExprId,
        esc: Escape,
        stage: Stage,
    },
    /// A part of a boolean attribute's value: like [`Op::Emit`], but a false value writes
    /// nothing (`literal_false=False`). Separate so `Emit`, the hottest instruction, does
    /// not test a flag.
    EmitIfTrue {
        expr: ExprId,
        esc: Escape,
        stage: Stage,
    },
    /// `prefix VALUE suffix` for a single-expression attribute; nothing if the converted
    /// value is `None` (or the default marker, whose default is absent).
    Attr {
        expr: ExprId,
        esc: Escape,
        prefix: TextRef,
        suffix: TextRef,
    },
    /// `tal:content`: if the value is the default marker, run the default body that follows;
    /// otherwise write the value and continue at `end`.
    Content {
        expr: ExprId,
        esc: Escape,
        end: u32,
    },
    /// [`Op::Content`] with `i18n:translate=""`: the value is translated first.
    ContentTranslate {
        expr: ExprId,
        esc: Escape,
        end: u32,
    },
    /// `tal:condition`: continue at `target` if the value is false.
    JumpIfNot {
        expr: ExprId,
        target: u32,
    },
    /// `tal:repeat` setup; the body follows, `next` is the matching [`Op::LoopNext`].
    LoopStart {
        info: u32,
        expr: ExprId,
        next: u32,
    },
    /// End of a loop body: whitespace, then the next item or the loop exit.
    LoopNext {
        info: u32,
        body: u32,
    },
    /// One `tal:define` assignment: back the names up (local only), evaluate, bind.
    Define {
        info: u32,
        expr: ExprId,
    },
    /// A local assignment of static text (`macroname` around a macro call).
    DefineText {
        info: u32,
        text: TextRef,
    },
    /// Restore a local assignment's names (in order), dropping its unwind entry.
    Undefine {
        info: u32,
    },
    /// `tal:omit-tag` with an expression: evaluate once and remember whether it is true.
    OmitTest {
        expr: ExprId,
    },
    /// Continue at `target` if the innermost omit test was true (the tag is left out).
    JumpIfOmitted {
        target: u32,
    },
    PopOmit,
    /// Evaluate a `tal:attributes` dictionary before the start tag (`Cache`).
    CacheValue {
        expr: ExprId,
    },
    PopValues {
        n: u32,
    },
    /// A static attribute that a later dictionary may override: its text (the attribute
    /// table's `prefix`) is written unless one of the `cached` start-tag dictionaries in its
    /// filters has its name. (The payload is in the table to keep `Op` at 24 bytes.)
    AttrStatic {
        info: u32,
        cached: u32,
    },
    /// A `tal:attributes` value (see [`AttrKind`]).
    AttrValue {
        info: u32,
        kind: AttrKind,
        cached: u32,
    },
    /// A single-expression interpolated attribute that is boolean or filtered.
    AttrLone {
        expr: ExprId,
        esc: Escape,
        info: u32,
        boolean: bool,
        cached: u32,
    },
    /// Start of a mixed interpolated attribute that is boolean or filtered: the prefix, then
    /// the parts (written by [`Op::Emit`]), then [`Op::AttrEnd`] checks the result.
    AttrBegin {
        info: u32,
    },
    AttrEnd {
        info: u32,
        boolean: bool,
        cached: u32,
    },
    /// A dictionary's items as attributes; the dictionary is cached value `index`.
    AttrDict {
        info: u32,
        index: u32,
        cached: u32,
    },
    /// `tal:switch`: evaluate once for the cases inside.
    Switch {
        expr: ExprId,
    },
    PopSwitch,
    /// `tal:case`, first step: unless the switch is cancelled, evaluate the case and compare
    /// it with the switch value. A comparison that is `False` (identity) goes on to
    /// [`Op::CaseDefault`]; another true one cancels the switch and continues at `matched`;
    /// a false one continues at `no_match`.
    CaseTest {
        expr: ExprId,
        no_match: u32,
        matched: u32,
    },
    /// `tal:case`, second step: evaluate the case *again* and compare it with the default
    /// marker; true cancels the switch and continues, false continues at `no_match`.
    CaseDefault {
        expr: ExprId,
        no_match: u32,
    },
    /// `tal:on-error`: sets the frame's fallback mark (Chameleon's one `__fallback` local per
    /// render function, shared by nested handlers) and enters the protected body. An
    /// `Exception` raised before the matching [`Op::EndTry`] binds `name` (always `error`),
    /// calls the error handler, truncates the output to the fallback mark and continues at
    /// `handler`.
    Try {
        handler: u32,
        name: NameId,
    },
    /// End of a protected body: leave it and skip the handler.
    EndTry {
        end: u32,
    },
    /// Evaluate and discard (a `<?python ?>` code block).
    Exec {
        expr: ExprId,
    },
    /// The slot resolution at the start of a macro function: `__slot_x =
    /// econtext['__slot_x'].pop()` (`None` on any error) for each name of the slot set.
    PopSlots {
        info: u32,
    },
    /// `metal:define-slot`: if the function resolved a fill for slot `slot`, run it (a new
    /// frame with a copy of the scope) and continue at `end`; otherwise run the default
    /// content that follows.
    DefineSlot {
        slot: u32,
        end: u32,
    },
    /// Before a macro call: register a `metal:fill-slot` in the scope's slot stacks.
    FillSlot {
        info: u32,
    },
    /// `metal:use-macro` / `metal:extend-macro`: evaluate the macro, call its `include`
    /// (natively when it is one of ours) with a copy of the scope, then
    /// `econtext.update(rcontext)`.
    UseMacro {
        expr: ExprId,
    },
    /// Where a `metal:define-macro` element stood: render that macro of this program
    /// (`__token = None`, then a call with a copy of the scope, then
    /// `econtext.update(rcontext)`).
    CallMacro {
        entry: u32,
    },
    /// `i18n:domain` / `i18n:context`: back the setting up and set it (string `value`).
    I18nSet {
        key: I18nKey,
        value: u32,
    },
    /// `i18n:target`: back `target_language` up, evaluate, set it.
    Target {
        expr: ExprId,
    },
    /// Restore the innermost i18n setting changed by [`Op::I18nSet`] or [`Op::Target`].
    I18nRestore,
    /// `i18n:translate`: open a translation stream.
    TranslateBegin {
        info: u32,
    },
    /// Close the stream: normalize its whitespace and append `translate(...)`.
    TranslateEnd {
        info: u32,
    },
    /// `i18n:name`: open the name's stream.
    NameBegin {
        info: u32,
    },
    /// Close it: the text becomes the mapping value, `${name}` is written instead.
    NameEnd {
        info: u32,
    },
    /// Push a value for a translation (see [`TrValue`]).
    TrValue {
        info: u32,
    },
    /// Capture what the instructions until [`Op::CaptureEnd`] write.
    CaptureBegin,
    /// Push the captured text as a value; for a boolean attribute (`boolean`), a non-empty
    /// result becomes the attribute's name and an empty one `None`.
    CaptureEnd {
        boolean: Option<TextRef>,
    },
    /// Translate the pushed value of an attribute and write it (see [`AttrTranslateInfo`]).
    AttrTranslate {
        info: u32,
        cached: u32,
    },
    /// Translate an interpolation from its pushed parts and write it (see
    /// [`InterpTranslateInfo`]).
    InterpTranslate {
        info: u32,
        cached: u32,
    },
    /// The end of a function: return to the caller.
    End,
}
