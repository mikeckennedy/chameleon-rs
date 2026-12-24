// Ported from Chameleon's src/chameleon/zpt/program.py (`MacroProgram`: `visit_element`,
// `visit_text`, `visit_comment`, `visit_cdata`, `visit_processing_instruction`,
// `visit_default`, `_check_attributes`, `_make_content_node`, `_create_attributes_nodes`,
// `_create_static_attributes`, `_maybe_trim`, `convert_data_attributes`,
// `validate_attributes`), modified: rewritten in Rust, building the typed tree of
// `crate::nodes` without compiling expressions (that is `crate::resolve`).

//! The ZPT program builder: element tree to program tree.
//!
//! Everything happens in the order Chameleon's `visit_element` does it, so the first error
//! a template contains is the one Chameleon reports: attribute validation, then the checks
//! of each TAL / METAL / i18n attribute, then the children.

use std::convert::Infallible;
use std::sync::{Arc, LazyLock};

use crate::entities::{EntityError, decode_htmlentities};
use crate::error::{CompileError, ErrorKind};
use crate::escape::{Escape, Quote};
use crate::i18n::{I18N_WHITELIST, parse_attributes as parse_i18n_attributes};
use crate::nodes::{
    Assign, Attr, AttrValue, AttrsId, Content, ContentKind, Define, Element, FillSlot, Interp, Node, Repeat, SlotsId,
    Start, Translation, Tree, UseMacro, Value, ValueId,
};
use crate::options::Options;
use crate::parser::{AttrKind, Element as ParsedElement, I18N_NS, Item, META_NS, METAL_NS, TAL_NS, Tag, XMLNS_NS};
use crate::pychars::is_space;
use crate::source::Span;
use crate::tal::{
    METAL_WHITELIST, Prepared, RawAttr, TAL_WHITELIST, content_kind, parse_attributes, parse_defines,
    parse_substitution, prepare_attributes, unquoted_rest,
};
use crate::tok::Tok;

/// Namespaces whose elements lose their tags and whose attributes are not output.
const DROP_NS: [&str; 4] = [TAL_NS, METAL_NS, I18N_NS, META_NS];
/// HTML's void elements, which never have an end tag (`strict_tags`).
const VOID_ELEMENTS: [&str; 13] =
    ["area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"];

/// Errors the builder raises; it never calls the expression compiler.
pub(crate) type BuildError = CompileError<Infallible>;
type Result<T> = std::result::Result<T, BuildError>;

/// `re_trim`: `($\s+|\s+^)` (MULTILINE), with Python's `\s`.
static TRIM: LazyLock<regex::Regex> = LazyLock::new(|| crate::pyre::compile_plain(r"(?m)($\s+|\s+^)", false));

/// A namespaced attribute (one entry of `ns_attrs`): its key's local name and its value.
#[derive(Debug, Clone)]
struct NsEntry {
    ns: Arc<str>,
    name: Tok,
    value: Tok,
}

/// Builds the program tree of `items` (parsed from `src`).
pub(crate) fn build(src: &str, items: &[Item], options: &Options) -> Result<Tree> {
    let mut b = Builder {
        src,
        options,
        last: Some(0),
        whitespace: "\n".to_owned(),
        switches: Vec::new(),
        use_macro: Vec::new(),
        slot_places: Vec::new(),
        interpolation: vec![true],
        place: Place { markup: Markup::Html, raw_text: false },
        nested: Place { markup: Markup::Html, raw_text: false },
        left: Left::No,
        macros: Vec::new(),
        registrations: 0,
        tree: Tree::default(),
    };
    let mut body = Vec::new();
    for item in items {
        if let Some(node) = b.visit(item)? {
            body.push(node);
        }
    }
    let mut tree = b.tree;
    tree.body = Node::Sequence(body);
    tree.macros = b.macros.into_iter().map(|(name, node, _)| (name, node.unwrap_or_default())).collect();
    Ok(tree)
}

struct Builder<'a> {
    src: &'a str,
    options: &'a Options,
    /// Code points on the last line of the most recent text node (`_last`); `None` right
    /// after a `tal:repeat` on a TAL element.
    last: Option<usize>,
    /// Whitespace placed between repeated items (`_whitespace`).
    whitespace: String,
    /// `_switches`: each open element's `tal:switch` value.
    switches: Vec<Option<Value>>,
    /// `_use_macro`: the slot list of each open `use-macro` / `extend-macro` element.
    use_macro: Vec<SlotsId>,
    /// For each of those, the place of what fills its slots.
    slot_places: Vec<Place>,
    /// `_interpolation`: whether `${...}` is interpolated in text (`meta:interpolation`).
    interpolation: Vec<bool>,
    /// What a browser takes the elements here for.
    place: Place,
    /// The same by the open elements alone, whatever an element before this one ended.
    nested: Place,
    /// Whether an element before this one, inside the current one, ended the `<svg>` or `<math>`
    /// around both: what follows is HTML then, up to an element that already held HTML.
    left: Left,
    /// `_macros`, in dictionary order: the first name token, the body, and which
    /// registration the body belongs to. Chameleon assigns `_macros[name] = slot` before
    /// visiting the element's children, so the *last registration* wins even when it is
    /// nested in the element registered first; the body is filled in once the element is
    /// complete, and only by that registration.
    macros: Vec<(Tok, Option<Node>, u32)>,
    /// Registrations so far (an id for each).
    registrations: u32,
    tree: Tree,
}

/// What `_make_content_node` needs: the key, the expression and whether to translate.
struct ContentSpec {
    kind: ContentKind,
    expr: Value,
    translate: Translation,
}

/// `omit` in `visit_element`.
enum Omit {
    No,
    Always,
    Expr(Value),
}

impl Builder<'_> {
    fn value(&mut self, source: Tok) -> Value {
        Value { id: self.next_id(), source }
    }

    fn next_id(&mut self) -> ValueId {
        let id = ValueId(self.tree.values);
        self.tree.values += 1;
        id
    }

    fn interp(&mut self, source: Tok, escape: Escape, translate: Translation) -> Interp {
        Interp { id: self.next_id(), source, escape, translate }
    }

    fn tok(&self, span: Span) -> Tok {
        Tok::span(self.src, span)
    }

    /// Characters on the last line of `text`, for `_last`.
    fn remember_last(&mut self, text: &str) {
        self.last = Some(text.rsplit('\n').next().unwrap_or_default().chars().count());
    }

    fn visit(&mut self, item: &Item) -> Result<Option<Node>> {
        // Recurses per nested element: fails before the native stack overflows (`crate::stack`).
        let _deep = crate::stack::enter()?;
        Ok(Some(match item {
            Item::Text(span) => self.visit_text(self.tok(*span)),
            Item::Comment(span) => return Ok(self.visit_comment(*span)),
            Item::Default(span) => Node::Text(span.text(self.src).to_owned()),
            Item::Cdata(span) => {
                let text = span.text(self.src);
                if !self.interpolating() || !text.contains("${") {
                    Node::Text(text.to_owned())
                } else {
                    Node::Interpolation(self.interp(self.tok(*span), Escape::Structure, Translation::Plain))
                }
            }
            Item::ProcessingInstruction { name, text, .. } => {
                let name = name.text(self.src);
                if name == "python" {
                    Node::CodeBlock(self.value(self.tok(*text)))
                } else {
                    // `'<?' + name + text + '?>'` is a plain `str`: no position.
                    self.visit_text(Tok::plain(format!("<?{name}{}?>", text.text(self.src))))
                }
            }
            Item::StartTag(tag) => {
                if self.options.strict_tags {
                    self.check_closed(tag)?;
                }
                self.visit_element(tag, None, &[])?
            }
            Item::Element(e) => {
                let ParsedElement { start, end, children } = &**e;
                self.visit_element(start, end.as_ref(), children)?
            }
        }))
    }

    /// `strict_tags` (chameleon-rs, opt-in): a start tag with no end tag is an empty element,
    /// so its TAL, METAL and i18n attributes cover none of the content after it. Chameleon
    /// accepts that silently, and the mistake surfaces far away (a `NameError` for a
    /// `tal:repeat` variable, content a `tal:condition` should have hidden). HTML void
    /// elements (`<input tal:attributes="...">`) have no content and stay allowed.
    fn check_closed(&self, tag: &Tag) -> Result<()> {
        let name = tag.name.text(self.src);
        let in_drop_ns = DROP_NS.contains(&&*tag.namespace.uri);
        if !in_drop_ns && VOID_ELEMENTS.iter().any(|v| v.eq_ignore_ascii_case(name)) {
            return Ok(());
        }
        let (ns, _) = self.attributes(tag)?;
        let what = if let Some(entry) = ns.iter().find(|e| DROP_NS.contains(&&*e.ns)) {
            let prefix = match &*entry.ns {
                TAL_NS => "tal",
                METAL_NS => "metal",
                I18N_NS => "i18n",
                _ => "meta",
            };
            format!("its {prefix}:{} applies", entry.name.text)
        } else if in_drop_ns {
            "it applies".to_owned()
        } else {
            return Ok(());
        };
        let message = format!(
            "Unclosed element <{name}>: {what} to the start tag only, not to the content after it. \
             Add the missing </{name}>, or end the tag with \"/>\" if it is meant to be empty."
        );
        // The name, not the whole tag: a tag at column 0 would lose the formatted source line
        // (Chameleon's `TemplateError.__str__` shows it only for a nonzero column).
        Err(CompileError::new(ErrorKind::Parse, message, tag.name))
    }

    fn interpolating(&self) -> bool {
        self.interpolation.last().copied().unwrap_or(true)
    }

    fn text_escape(&self) -> Escape {
        if self.options.escape { Escape::Text } else { Escape::Structure }
    }

    fn visit_text(&mut self, text: Tok) -> Node {
        self.remember_last(&text.text);
        let translate = if self.options.implicit_i18n_translate { Translation::Translated } else { Translation::Plain };
        if self.interpolating() && text.text.contains("${") {
            return Node::Interpolation(self.interp(text, self.text_escape(), translate));
        }
        let text = text.text.replace("$$", "$");
        if translate == Translation::Plain {
            return Node::Text(text);
        }
        // `re.search(r'(\s*)(.*\S)(\s*)', node, flags=re.DOTALL)`.
        let trimmed = text.trim_matches(is_space);
        if trimmed.is_empty() {
            return Node::Text(text);
        }
        let start = text.len() - text.trim_start_matches(is_space).len();
        let prefix = &text[..start];
        let suffix = &text[start + trimmed.len()..];
        let normalized = trimmed.split(is_space).filter(|s| !s.is_empty()).collect::<Vec<_>>().join(" ");
        Node::Sequence(vec![
            Node::Text(prefix.to_owned()),
            Node::Translate { msgid: Tok::plain(normalized.clone()), body: Box::new(Node::Text(normalized)) },
            Node::Text(suffix.to_owned()),
        ])
    }

    fn visit_comment(&mut self, span: Span) -> Option<Node> {
        let text = span.text(self.src);
        if text.starts_with("<!--!") {
            return None;
        }
        if !self.options.enable_comment_interpolation {
            return Some(Node::Text(text.to_owned()));
        }
        if text.starts_with("<!--?") {
            return Some(Node::Text(format!("<!--{}", text.trim_start_matches(['<', '!', '-', '?']))));
        }
        if !self.interpolating() || !text.contains("${") {
            return Some(Node::Text(text.to_owned()));
        }
        // `node[:4]`, `node[4:-3]` and `node[-3:]`, in code points as Python slices: the token
        // starts with `<!--` (4 bytes), and need not end with `-->` (an unclosed comment), so
        // its last 3 characters may be multi-byte, or overlap the prefix.
        let tail = text.char_indices().rev().nth(2).map_or(0, |(i, _)| i);
        let inner = self.tok(span.sub(4, tail.max(4)));
        let escape = self.text_escape();
        Some(Node::Sequence(vec![
            Node::Text(text[..4].to_owned()),
            Node::Interpolation(self.interp(inner, escape, Translation::Plain)),
            Node::Text(text[tail..].to_owned()),
        ]))
    }

    /// `_maybe_trim`. Chameleon applies the regex to whatever it gets; for a tag part that is
    /// `None` that is a `TypeError`.
    fn trim(&self, s: Option<&str>, token: Span) -> Result<String> {
        if !self.options.trim_attribute_space {
            return Ok(s.unwrap_or_default().to_owned());
        }
        let Some(s) = s else {
            return Err(CompileError::new(
                ErrorKind::Type,
                "expected string or bytes-like object, got 'NoneType'",
                token,
            ));
        };
        Ok(TRIM.replace_all(s, " ").into_owned())
    }

    fn opt_text(&self, span: Option<Span>) -> Option<&str> {
        span.map(|s| s.text(self.src))
    }

    /// The namespaced attributes (`ns_attrs`) and the attribute list, as Chameleon sees them
    /// after `convert_data_attributes` and entity decoding.
    fn attributes(&self, start: &Tag) -> Result<(Vec<NsEntry>, Vec<RawAttr>)> {
        let value_of = |kind: AttrKind, span: Span| {
            if kind == AttrKind::Valueless { Tok::plain("") } else { self.tok(span) }
        };
        let mut ns: Vec<NsEntry> = start
            .ns_attrs
            .iter()
            .map(|a| NsEntry { ns: a.ns.clone(), name: self.tok(a.name_span), value: value_of(a.kind, a.value) })
            .collect();
        let mut attrs: Vec<RawAttr> = start
            .attrs
            .iter()
            .map(|a| RawAttr {
                name: self.tok(a.name),
                value: value_of(a.kind, a.value),
                quote: if a.kind == AttrKind::Quoted { a.quote.text(self.src).to_owned() } else { String::new() },
                space: a.space.text(self.src).to_owned(),
                eq: if a.kind == AttrKind::Valueless { String::new() } else { a.eq.text(self.src).to_owned() },
                rest: String::new(),
            })
            .collect();
        if let (Some(last), Some(suffix)) = (start.attrs.last(), start.suffix)
            && last.kind == AttrKind::Unquoted
            && let Some(attr) = attrs.last_mut()
        {
            unquoted_rest(suffix.text(self.src)).clone_into(&mut attr.rest);
        }
        if self.options.enable_data_attributes {
            attrs = convert_data_attributes(start, attrs, &mut ns)?;
        }
        for entry in &mut ns {
            if &*entry.ns == TAL_NS || &*entry.ns == METAL_NS {
                let decoded = decode_htmlentities(&entry.value.text, self.options.surrogate_base)
                    .map_err(|e| entity_error(e, &entry.value))?;
                if let std::borrow::Cow::Owned(decoded) = decoded {
                    entry.value = entry.value.with_text(decoded);
                }
            }
        }
        for (namespace, whitelist) in [(TAL_NS, TAL_WHITELIST), (METAL_NS, METAL_WHITELIST), (I18N_NS, I18N_WHITELIST)]
        {
            if let Some(bad) = ns.iter().find(|e| &*e.ns == namespace && !whitelist.contains(&e.name.text.as_str())) {
                let message = format!("Bad attribute for namespace '{namespace}'");
                return Err(CompileError::new(ErrorKind::Compilation, message, &bad.name));
            }
        }
        Ok((ns, attrs))
    }

    fn visit_element(&mut self, start: &Tag, end: Option<&Tag>, children: &[Item]) -> Result<Node> {
        let _deep = crate::stack::enter()?;
        let (ns, attrs) = self.attributes(start)?;
        let namespace = &*start.namespace.uri;
        check_attributes(&ns, namespace)?;

        if let Some(n) = self.last {
            self.whitespace = format!("\n{}", " ".repeat(n));
        }
        let switch = clause(&ns, TAL_NS, "switch").map(|clause| self.value(clause));
        self.switches.push(switch.clone());

        // How `tal:content`, `tal:replace` and `tal:on-error` write their values.
        let translate = if clause(&ns, I18N_NS, "translate").is_some_and(|t| t.is_empty()) {
            Translation::Translated
        } else {
            Translation::Plain
        };
        let use_macro = nonempty_clause(&ns, METAL_NS, "use-macro");
        let extend = use_macro.is_none();
        let macro_clause = use_macro.or_else(|| nonempty_clause(&ns, METAL_NS, "extend-macro"));
        let (outer_place, outer_nested) = (self.place, self.nested);
        self.start_apart(&ns);
        let (own_place, own_nested) = (self.place, self.nested);
        let (shape, static_attrs) = match macro_clause {
            Some(clause) => (Shape::Macro(self.macro_call(clause, extend)), Vec::new()),
            None => self.tag(start, end, &ns, &attrs, translate)?,
        };

        let define_slot = clause(&ns, METAL_NS, "define-slot");
        let assigns = self.assigns(&ns)?;
        let attrs = self.static_attrs_id(static_attrs);
        let case = self.case(&ns)?;
        let repeat = self.repeat(&ns, namespace)?;
        let condition = clause(&ns, TAL_NS, "condition").map(|clause| self.value(clause));
        let domain = clause(&ns, I18N_NS, "domain");
        let tx_context = clause(&ns, I18N_NS, "context");
        // `TARGET` is a lambda over `clause`, which the `i18n:name` lookup below reassigns
        // before `wrap()` calls it: with both attributes the target expression is the
        // `i18n:name` value.
        let name_clause = clause(&ns, I18N_NS, "name");
        let target = clause(&ns, I18N_NS, "target").map(|clause| self.value(name_clause.clone().unwrap_or(clause)));
        let name = name_clause.filter(|c| !c.strip().is_empty());
        let wrappers =
            Wrappers { define_slot, assigns, attrs, case, repeat, condition, switch, domain, tx_context, target };

        let fill_slot = self.register_fill_slot(&ns, matches!(shape, Shape::Macro(_)))?;
        let define_macro = self.register_macro(&ns)?;
        let on_error = self.on_error(&ns, start, &shape, translate);
        let interpolation = self.interpolation_setting(&ns)?;
        self.interpolation.push(interpolation);
        let outer_left = std::mem::take(&mut self.left);
        let written = Written::of(start, &ns);
        let computed = clause(&ns, TAL_NS, "attributes").is_some() || clause(&ns, I18N_NS, "attributes").is_some();
        self.place = own_place.enter(start, self.src, computed, written);
        self.nested = own_nested.enter(start, self.src, computed, written);
        if clause(&ns, TAL_NS, "repeat").is_some() && !self.place.markup.holds_html() {
            // What ends the `<svg>` in one round has ended it for the next.
            self.place.markup = Markup::Foreign;
        }
        if matches!(shape, Shape::Macro(_)) {
            // The macro's element is written, not this one, and of what is in it only what fills a slot.
            let mut place = self.place.or(self.nested);
            place.markup = place.markup.or(own_place.markup).or(own_nested.markup);
            (self.place, self.nested) = (place, place);
            if let Some(slots) = self.slot_places.last_mut() {
                *slots = place;
            }
        }

        let mut body = Vec::with_capacity(children.len());
        for child in children {
            if let Some(node) = self.visit(child)? {
                body.push(node);
            }
        }

        self.switches.pop();
        self.interpolation.pop();
        let left = left_by(own_place.markup, start, self.src, computed, written, &ns, self.left);
        (self.place, self.nested) = (outer_place.after(left), outer_nested);
        self.left = outer_left.max(left);
        if matches!(&shape, Shape::Macro(m) if !m.extend) {
            // Chameleon pops only for `use-macro`: an `extend-macro` element's slot list
            // stays on the stack.
            self.use_macro.pop();
            self.slot_places.pop();
        }

        let mut node = wrappers.wrap(shape.into_node(body));
        if let Some((slots, i)) = fill_slot
            && let Some(slot) = self.tree.slot_lists.get_mut(slots.0 as usize).and_then(|l| l.get_mut(i))
        {
            slot.body = crate::stack::deep_clone(&node);
        }
        if let Some((at, id, clause)) = define_macro {
            if let Some(entry) = self.macros.get_mut(at)
                && entry.2 == id
            {
                entry.1 = Some(node);
            }
            node = Node::UseInternalMacro(clause);
        }
        if let Some(name) = name {
            node = Node::Name { name, body: Box::new(node) };
        }
        if let Some(fallback) = on_error {
            node = Node::OnError { fallback: Box::new(fallback), body: Box::new(node) };
        }
        Ok(node)
    }

    /// The place of an element that is written somewhere else than here, or without what comes
    /// before it: a macro's body, what fills a slot, and an `i18n:name`, which a translation may
    /// use without the others.
    fn start_apart(&mut self, ns: &[NsEntry]) {
        let fills = clause(ns, METAL_NS, "fill-slot").is_some();
        if !fills && clause(ns, METAL_NS, "define-macro").is_none() && clause(ns, I18N_NS, "name").is_none() {
            return;
        }
        let mut place = self.place.or(self.nested);
        // The elements between the call and the slot aren't written. `macro_call` has not run yet.
        if fills && let Some(slot) = self.slot_places.last() {
            place = place.or(*slot);
        }
        if !place.markup.holds_html() {
            // An SVG macro can be used in a `<math>`, where a `<title>` holds no HTML.
            place.markup = Markup::Foreign;
        }
        (self.place, self.nested) = (place, place);
    }

    /// `metal:use-macro` or `metal:extend-macro` (`extend`): opens the call's slot list.
    fn macro_call(&mut self, clause: Tok, extend: bool) -> UseMacro {
        let slots = SlotsId(u32::try_from(self.tree.slot_lists.len()).unwrap_or(u32::MAX));
        self.tree.slot_lists.push(Vec::new());
        self.use_macro.push(slots);
        self.slot_places.push(self.place); // `visit_element` sets it, in the element
        let macroname = clause.text.rsplit('/').next().unwrap_or_default().to_owned();
        UseMacro { expr: self.value(clause), slots, extend, macroname }
    }

    /// An element that calls no macro: its tag and what goes in it, and its static attributes.
    /// `translate` is for `tal:content` and `tal:replace`.
    fn tag(
        &mut self,
        start: &Tag,
        end: Option<&Tag>,
        ns: &[NsEntry],
        attrs: &[RawAttr],
        translate: Translation,
    ) -> Result<(Shape, Vec<(String, String)>)> {
        let content = clause(ns, TAL_NS, "content").map(|clause| self.content_spec(&clause, translate));
        // An empty element with content gets an end tag.
        let opened = content.is_some() && end.is_none();
        let translate_body = clause(ns, I18N_NS, "translate").filter(|_| {
            nonempty_clause(ns, TAL_NS, "content").is_none() && nonempty_clause(ns, TAL_NS, "replace").is_none()
        });

        let tal = tal_attributes(ns)?;
        let i18n = i18n_attributes(ns)?;
        let prepared = prepare_attributes(attrs, tal, &i18n, &dropped_names(ns, attrs));
        let static_attrs = static_attributes(&prepared);
        let (attrs, rest_written) = self.attribute_nodes(&prepared, &i18n)?;

        let name = start.name.text(self.src);
        let open = format!("{}{name}", self.trim(Some(start.prefix.text(self.src)), start.span)?);
        let close = if opened {
            ">".to_owned()
        } else {
            let text = self.opt_text(start.suffix).map(|t| t.get(rest_written..).unwrap_or_default());
            self.trim(text, start.span)?
        };
        let end = match end {
            Some(end) => Some(self.end_tag(end)?),
            None => opened.then(|| format!("</{name}>")),
        };

        let omit = match clause(ns, TAL_NS, "omit-tag").map(|clause| clause.strip()) {
            None => Omit::No,
            Some(clause) if clause.is_empty() => Omit::Always,
            Some(clause) => Omit::Expr(self.value(clause)),
        };
        let replace = clause(ns, TAL_NS, "replace").map(|clause| self.content_spec(&clause, translate));
        let keep_tags = !matches!(omit, Omit::Always) && !DROP_NS.contains(&&*start.namespace.uri);
        let start = Start { open, attrs, close };
        Ok((Shape::Tag { start, end, content, translate: translate_body, replace, omit, keep_tags }, static_attrs))
    }

    fn content_spec(&mut self, clause: &Tok, translate: Translation) -> ContentSpec {
        let (key, expr) = parse_substitution(clause);
        ContentSpec { kind: content_kind(key.as_ref()), expr: self.value(expr), translate }
    }

    fn end_tag(&self, end: &Tag) -> Result<String> {
        Ok(format!(
            "{}{}{}{}",
            self.trim(Some(end.prefix.text(self.src)), end.span)?,
            end.name.text(self.src),
            self.opt_text(end.space).unwrap_or_default(),
            self.trim(self.opt_text(end.suffix), end.span)?
        ))
    }

    /// `tal:define`.
    fn assigns(&mut self, ns: &[NsEntry]) -> Result<Vec<Assign>> {
        let Some(clause) = clause(ns, TAL_NS, "define") else { return Ok(Vec::new()) };
        let defines = parse_defines(&clause).map_err(invalid_define)?;
        Ok(defines
            .into_iter()
            .map(|d| Assign { names: d.names, visibility: d.visibility, expr: self.value(d.expr) })
            .collect())
    }

    /// `tal:case`: the value of the switch it belongs to, and its own.
    ///
    /// Chameleon's search loop rebinds `switch`, so an element with `tal:case` and no
    /// switch of its own also gets `Cache([parent switch])`; that cache is a no-op (the
    /// value is cached already, or the case fails its assertion first), so it is left out.
    fn case(&mut self, ns: &[NsEntry]) -> Result<Option<(Value, Value)>> {
        let Some(clause) = clause(ns, TAL_NS, "case") else { return Ok(None) };
        let Some(switch) = self.switches.iter().rev().find_map(Clone::clone) else {
            return Err(CompileError::new(ErrorKind::Language, "Must define switch on a parent element.", clause));
        };
        // The element's own switch is not cached where its case is compiled: a
        // language error, as in Chameleon.
        if matches!(self.switches.last(), Some(Some(_))) {
            return Err(CompileError::new(
                ErrorKind::Language,
                "The case statement cannot be used on the same element as the switch statement.",
                clause,
            ));
        }
        Ok(Some((switch, self.value(clause))))
    }

    /// `tal:repeat`, its body still empty.
    fn repeat(&mut self, ns: &[NsEntry], namespace: &str) -> Result<Option<Repeat>> {
        let Some(clause) = clause(ns, TAL_NS, "repeat") else { return Ok(None) };
        let mut defines = parse_defines(&clause).map_err(invalid_define)?;
        if defines.len() != 1 {
            return Err(CompileError::new(ErrorKind::Assertion, "", Tok::plain("")));
        }
        let define = defines.remove(0);
        let expr = self.value(define.expr);
        let mut whitespace = self.whitespace.clone();
        if namespace == TAL_NS {
            self.last = None;
            whitespace.trim_start_matches('\n').clone_into(&mut self.whitespace);
            whitespace = String::new();
        }
        Ok(Some(Repeat { names: define.names, expr, visibility: define.visibility, whitespace, body: Node::Empty }))
    }

    /// `metal:fill-slot`: registered with the macro call around it, its body filled in once the
    /// element is complete. Returns where it is.
    fn register_fill_slot(&mut self, ns: &[NsEntry], calls_macro: bool) -> Result<Option<(SlotsId, usize)>> {
        let Some(clause) = clause(ns, METAL_NS, "fill-slot") else { return Ok(None) };
        if clause.strip().is_empty() {
            let message = "Must provide a non-trivial string for metal:fill-slot.";
            return Err(CompileError::new(ErrorKind::Language, message, &clause));
        }
        // The slot list of the element's own macro call is not the one it fills.
        let back = 1 + usize::from(calls_macro);
        let Some(&slots) = self.use_macro.len().checked_sub(back).and_then(|i| self.use_macro.get(i)) else {
            let message = "Cannot use metal:fill-slot without metal:use-macro.";
            return Err(CompileError::new(ErrorKind::Language, message, &clause));
        };
        let Some(list) = self.tree.slot_lists.get_mut(slots.0 as usize) else {
            return Err(CompileError::new(ErrorKind::Unsupported, "internal: slot list missing", &clause));
        };
        list.push(FillSlot { name: clause, body: Node::Empty });
        Ok(Some((slots, list.len() - 1)))
    }

    /// `metal:define-macro`: its place in `macros`, the registration's id and its name.
    fn register_macro(&mut self, ns: &[NsEntry]) -> Result<Option<(usize, u32, Tok)>> {
        let Some(name) = clause(ns, METAL_NS, "define-macro") else { return Ok(None) };
        if clause(ns, METAL_NS, "fill-slot").is_some() {
            let message = "Can't have 'fill-slot' and 'define-macro' on the same element.";
            return Err(CompileError::new(ErrorKind::Language, message, name));
        }
        self.registrations += 1;
        let id = self.registrations;
        let at = if let Some(i) = self.macros.iter().position(|(n, _, _)| n.text == name.text) {
            self.macros[i].2 = id;
            i
        } else {
            self.macros.push((name.clone(), None, id));
            self.macros.len() - 1
        };
        Ok(Some((at, id, name)))
    }

    /// `tal:on-error`: the fallback, in the element's tag if that is always written.
    fn on_error(&mut self, ns: &[NsEntry], start: &Tag, shape: &Shape, translate: Translation) -> Option<Node> {
        let clause = clause(ns, TAL_NS, "on-error")?;
        let content = content_node_of(self.content_spec(&clause, translate), None);
        let Shape::Tag { start: tag, end, omit: Omit::No, keep_tags: true, .. } = shape else {
            return Some(content);
        };
        // The static attributes, whatever `tal:attributes` holds: the fallback
        // evaluates none of its dictionaries, so none of them filters.
        let mut attrs = tag.attrs.clone();
        attrs.retain_mut(|attr| match attr {
            Attr::Static { filters, .. } => {
                filters.clear();
                true
            }
            _ => false,
        });
        let (close, end) = match end {
            Some(end) => (tag.close.clone(), end.clone()),
            None => (">".to_owned(), format!("</{}>", start.name.text(self.src))),
        };
        Some(Node::Element(Box::new(Element {
            start: Start { open: tag.open.clone(), attrs, close },
            end: Some(end),
            content,
            omit: None,
        })))
    }

    /// `meta:interpolation`, or the setting of the element around.
    fn interpolation_setting(&self, ns: &[NsEntry]) -> Result<bool> {
        match clause(ns, META_NS, "interpolation") {
            Some(c) if c.text == "false" || c.text == "off" => Ok(false),
            Some(c) if c.text == "true" || c.text == "on" => Ok(true),
            None => Ok(self.interpolating()),
            Some(c) => Err(CompileError::new(ErrorKind::Language, "Bad interpolation setting.", c)),
        }
    }

    /// Every element gets its own `attrs` dictionary, even an empty one: in Chameleon two
    /// elements never share a `Static` object.
    fn static_attrs_id(&mut self, attrs: Vec<(String, String)>) -> AttrsId {
        self.tree.static_attrs.push(attrs);
        AttrsId(u32::try_from(self.tree.static_attrs.len() - 1).unwrap_or(u32::MAX))
    }

    /// `_create_attributes_nodes`, and how many bytes of the tag's close it wrote inside an
    /// attribute (see [`crate::tal::unquoted_rest`]).
    fn attribute_nodes(&mut self, prepared: &[Prepared], i18n: &[(Tok, Option<Tok>)]) -> Result<(Vec<Attr>, usize)> {
        let mut out = Vec::with_capacity(prepared.len());
        let mut rest_written = 0;
        // Each attribute is filtered by the dictionaries that come after it.
        let dict_positions: Vec<usize> =
            prepared.iter().enumerate().filter(|(_, p)| p.name.is_none()).map(|(i, _)| i).collect();
        let filters_after = |i: usize| -> Vec<u32> {
            dict_positions
                .iter()
                .enumerate()
                .filter(|&(_, &pos)| pos > i)
                .map(|(n, _)| u32::try_from(n).unwrap_or(u32::MAX))
                .collect()
        };
        for (i, p) in prepared.iter().enumerate() {
            let name = p.name.as_ref().map(|n| n.text.clone());
            let implicit = name.as_deref().is_some_and(|n| self.options.is_implicit_i18n(n));
            let mut msgid: Option<Option<String>> = name
                .as_deref()
                .and_then(|n| i18n.iter().find(|(a, _)| a.text == n))
                .map(|(_, m)| m.as_ref().map(|m| m.text.clone()));
            let computed = p.expr.is_some() || msgid.is_some() || implicit;
            let Delimiters { eq, quote: quote_text, valueless, unquoted } =
                delimiters(p, computed, self.place.raw_text);
            let quote = match quote_text {
                "'" => Quote::Single,
                "" => Quote::Unquoted,
                _ => Quote::Double,
            };
            let boolean = name.as_deref().is_some_and(|n| self.options.is_boolean(n));
            let (value, default) = match (&p.expr, &p.text) {
                (None, Some(text)) if text.text.contains("${") => {
                    let translate = if implicit && msgid.is_none() && !boolean {
                        Translation::Translated
                    } else {
                        Translation::Plain
                    };
                    let interp = self.interp(text.clone(), Escape::Attr(quote), translate);
                    (AttrValue::Interp { interp, boolean, name: name.clone().unwrap_or_default() }, None)
                }
                (Some(expr), text) => {
                    let default = text.as_ref().map(|t| t.text.clone());
                    match &name {
                        None => {
                            let decoded = decoded(expr, self.options.surrogate_base)?;
                            let exclude =
                                prepared[i..].iter().filter_map(|q| q.name.as_ref().map(|n| n.text.clone())).collect();
                            out.push(Attr::Dict {
                                expr: self.value(decoded),
                                exclude,
                                bool_names: self.options.boolean_attributes.clone(),
                            });
                            continue;
                        }
                        Some(n) if boolean => {
                            (AttrValue::Boolean { expr: self.value(expr.clone()), name: n.clone() }, default)
                        }
                        Some(_) => {
                            let decoded = decoded(expr, self.options.surrogate_base)?;
                            (AttrValue::Subst { expr: self.value(decoded), quote }, default)
                        }
                    }
                }
                (None, text) => {
                    let text = text.as_ref().map(|t| t.text.clone()).unwrap_or_default();
                    if msgid.is_none() && implicit {
                        msgid = Some(Some(text.clone()));
                    }
                    (AttrValue::Static(text.clone()), Some(text))
                }
            };
            let Some(name) = name else { continue };
            let value = match msgid {
                Some(msgid) => AttrValue::Translate { msgid, value: Box::new(value) },
                None => value,
            };
            let space = self.trim(Some(&p.space), Span::default())?;
            // What the `default` marker writes, where the prefix adds quotes the source lacks.
            let as_written = (valueless || unquoted).then(|| {
                let text = p.text.as_ref().map(|t| t.text.as_str()).unwrap_or_default();
                format!("{space}{name}{}{text}{}", p.eq, p.rest)
            });
            let suffix = if unquoted {
                rest_written = rest_written.max(p.rest.len());
                format!("{}{quote_text}", p.rest.replace('"', "&quot;"))
            } else {
                quote_text.to_owned()
            };
            // Other whitespace after the `=` (a no-break space, say) starts the value in a browser.
            let (eq, value_start) = if unquoted { eq.split_at(eq.len() - odd_space(eq)) } else { (eq, "") };
            let prefix = format!("{space}{name}{eq}{quote_text}{value_start}");
            let filters = filters_after(i);
            out.push(match value {
                AttrValue::Static(text) => Attr::Static { text: format!("{prefix}{text}{quote_text}"), name, filters },
                value => Attr::Dynamic { name, prefix, suffix, value, default, as_written, filters },
            });
        }
        Ok((out, rest_written))
    }
}

/// The value of an element's `namespace:name` attribute.
fn clause(ns: &[NsEntry], namespace: &str, name: &str) -> Option<Tok> {
    ns.iter().find(|e| &*e.ns == namespace && e.name.text == name).map(|e| e.value.clone())
}

fn nonempty_clause(ns: &[NsEntry], namespace: &str, name: &str) -> Option<Tok> {
    clause(ns, namespace, name).filter(|c| !c.is_empty())
}

/// `convert_data_attributes`: `data-tal-content` is `tal:content`, and so on. Those attributes
/// go into `ns`; the others are returned.
fn convert_data_attributes(start: &Tag, attrs: Vec<RawAttr>, ns: &mut Vec<NsEntry>) -> Result<Vec<RawAttr>> {
    let mut kept = Vec::with_capacity(attrs.len());
    for attr in attrs {
        let Some((prefix, name)) = split_data_name(&attr.name) else {
            kept.push(attr);
            continue;
        };
        let uri = start
            .ns_map
            .get(Some(&prefix))
            .ok_or_else(|| CompileError::new(ErrorKind::Key, prefix.clone(), Tok::plain(prefix.clone())))?;
        match ns.iter_mut().find(|e| e.ns == uri.uri && e.name.text == name.text) {
            Some(entry) => entry.value = attr.value,
            None => ns.push(NsEntry { ns: uri.uri.clone(), name, value: attr.value }),
        }
    }
    Ok(kept)
}

/// The prefix and the local name of an attribute called `data-<prefix>-<name>`.
fn split_data_name(attribute: &Tok) -> Option<(String, Tok)> {
    if !attribute.text.starts_with("data-") {
        return None;
    }
    let rest = attribute.slice_from("data-".len());
    let (prefix, name) = rest.text.split_once('-')?;
    // `name.split('-', 1)`: the second part's position skips the prefix but not the separator.
    let pos = rest.pos.map(|q| q.plus(prefix.chars().count()));
    Some((prefix.to_owned(), Tok { text: name.to_owned(), pos }))
}

/// `_check_attributes`.
fn check_attributes(ns: &[NsEntry], namespace: &str) -> Result<()> {
    if DROP_NS.contains(&namespace)
        && let Some(clause) = nonempty_clause(ns, TAL_NS, "attributes")
    {
        let message = format!("Dynamic attributes not allowed on elements of the namespace: {namespace}.");
        return Err(CompileError::new(ErrorKind::Language, message, clause));
    }
    if let Some(script) = clause(ns, TAL_NS, "script") {
        return Err(CompileError::new(ErrorKind::Language, "The script attribute is unsupported.", script));
    }
    let Some(content) = nonempty_clause(ns, TAL_NS, "content") else { return Ok(()) };
    if nonempty_clause(ns, TAL_NS, "replace").is_some() {
        let message = "You cannot use tal:content and tal:replace at the same time.";
        return Err(CompileError::new(ErrorKind::Language, message, content));
    }
    if nonempty_clause(ns, I18N_NS, "translate").is_some() {
        let message = "You cannot use tal:content with non-trivial i18n:translate.";
        return Err(CompileError::new(ErrorKind::Language, message, content));
    }
    Ok(())
}

fn tal_attributes(ns: &[NsEntry]) -> Result<Vec<(Option<Tok>, Tok)>> {
    let Some(clause) = clause(ns, TAL_NS, "attributes") else { return Ok(Vec::new()) };
    parse_attributes(&clause)
        .map_err(|part| CompileError::new(ErrorKind::Language, "Duplicate attribute name in attributes.", part))
}

fn i18n_attributes(ns: &[NsEntry]) -> Result<Vec<(Tok, Option<Tok>)>> {
    let Some(clause) = clause(ns, I18N_NS, "attributes") else { return Ok(Vec::new()) };
    parse_i18n_attributes(&clause).map_err(|(message, token)| CompileError::new(ErrorKind::Compilation, message, token))
}

/// The names of the attributes that are not output: those of [`DROP_NS`] and their `xmlns`
/// declarations. `attrs` and `ns` are paired by position, as Chameleon's `prepare_attributes`
/// pairs them.
fn dropped_names(ns: &[NsEntry], attrs: &[RawAttr]) -> Vec<String> {
    attrs
        .iter()
        .zip(ns)
        .filter(|(attr, entry)| {
            DROP_NS.contains(&&*entry.ns) || (&*entry.ns == XMLNS_NS && DROP_NS.contains(&attr.value.text.as_str()))
        })
        .map(|(attr, _)| attr.name.text.clone())
        .collect()
}

fn invalid_define(part: Tok) -> BuildError {
    CompileError::new(ErrorKind::Language, "Invalid define syntax", part)
}

/// The `=` and the quote an attribute is written with.
struct Delimiters<'p> {
    eq: &'p str,
    quote: &'p str,
    /// It has neither in the source, and gets both.
    valueless: bool,
    /// It has no quotes in the source, and gets them.
    unquoted: bool,
}

/// How many bytes follow the `=` and HTML's own whitespace (the parser's is Python's).
fn odd_space(eq: &str) -> usize {
    let after = eq.split_once('=').map_or("", |(_, after)| after);
    after.trim_start_matches([' ', '\t', '\n', '\x0c', '\r']).len()
}

/// Whether an element's tag is written.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Written {
    Never,
    /// `tal:omit-tag` decides.
    Maybe,
    /// Wherever its children are.
    Always,
}

impl Written {
    fn of(tag: &Tag, ns: &[NsEntry]) -> Written {
        let omit = clause(ns, TAL_NS, "omit-tag");
        if DROP_NS.contains(&&*tag.namespace.uri) || omit.as_ref().is_some_and(|omit| omit.strip().is_empty()) {
            Written::Never
        } else if omit.is_some() {
            Written::Maybe
        } else {
            Written::Always
        }
    }
}

/// Whether a browser has ended an `<svg>` or `<math>` before its end tag.
#[derive(Clone, Copy, Default, PartialEq, Eq, PartialOrd, Ord)]
enum Left {
    #[default]
    No,
    /// It depends on the data, a macro or a translation.
    Maybe,
    Yes,
}

/// What a browser takes the elements in some place for.
#[derive(Clone, Copy)]
struct Place {
    markup: Markup,
    /// Inside a `<script>` or `<style>` of HTML, where a tag is text to a browser: its unquoted
    /// attributes stay unquoted (see [`delimiters`]).
    raw_text: bool,
}

impl Place {
    /// Inside the element `tag`, which is here.
    fn enter(mut self, tag: &Tag, src: &str, computed: bool, written: Written) -> Place {
        let raw_text = self.markup.holds_html() && is_raw_text(tag.name.text(src));
        let markup = self.markup.inside(tag, src, computed);
        match written {
            Written::Never => {}
            Written::Maybe => self.markup = self.markup.or(markup),
            Written::Always => {
                self.markup = markup;
                self.raw_text |= raw_text;
            }
        }
        self
    }

    /// After an element that ended the `<svg>` or `<math>` around it, or not.
    fn after(mut self, left: Left) -> Place {
        self.markup = match (self.markup, left) {
            (markup, Left::No) => markup,
            (markup, _) if markup.holds_html() => markup,
            (_, Left::Maybe) => Markup::Foreign,
            // Or it is in an `<mi>`, which goes on.
            (Markup::Foreign, Left::Yes) => Markup::MathText,
            (_, Left::Yes) => Markup::Html,
        };
        self
    }

    /// One of two places: a tag is text only if it is in both.
    fn or(self, other: Place) -> Place {
        Place { markup: self.markup.or(other.markup), raw_text: self.raw_text && other.raw_text }
    }
}

/// What a browser's HTML parser takes the children of an element for (the HTML standard's
/// "tree construction dispatcher" and its integration points).
#[derive(Clone, Copy, PartialEq, Eq)]
enum Markup {
    Html,
    Svg,
    Math,
    /// In an `<mi>`, `<mo>`, `<mn>`, `<ms>` or `<mtext>`: HTML, but for two `MathML` elements.
    MathText,
    /// In an `<annotation-xml>`: `MathML`, but for an `<svg>`.
    Annotation,
    /// It can't be told, but it may be SVG or `MathML`. A value gets its quotes, as there.
    Foreign,
}

impl Markup {
    fn holds_html(self) -> bool {
        matches!(self, Markup::Html | Markup::MathText)
    }

    /// One of the two, unknown which.
    fn or(self, other: Markup) -> Markup {
        if self == other {
            self
        } else if self.holds_html() && other.holds_html() {
            Markup::MathText
        } else {
            Markup::Foreign
        }
    }

    /// What the element `tag` holds, which is itself in `self`. An `<svg>` in a `<math>`, or
    /// the other way round, is only an element of that name. `computed`: `tal:attributes` or a
    /// translation may remove or replace its attributes.
    fn inside(self, tag: &Tag, src: &str, computed: bool) -> Markup {
        let name = tag.name.text(src);
        let is = |names: &[&str]| names.iter().any(|n| name.eq_ignore_ascii_case(n));
        // An `<x:title>` is an unknown element.
        if name.contains(':') {
            return self;
        }
        if self.holds_html() {
            return if self == Markup::MathText && is(&["mglyph", "malignmark"]) {
                Markup::Math
            } else if is(&["svg"]) {
                Markup::Svg
            } else if is(&["math"]) {
                Markup::Math
            } else {
                Markup::Html
            };
        }
        match leaves_foreign_content(tag, src, computed) {
            Left::Yes => return Markup::Html,
            Left::Maybe => return Markup::Foreign,
            Left::No => {}
        }
        match self {
            Markup::Foreign => Markup::Foreign,
            Markup::Svg if is(&SVG_HOLDS_HTML) => Markup::Html,
            Markup::Svg => Markup::Svg,
            Markup::Annotation if is(&["svg"]) => Markup::Svg,
            _ if is(&MATH_HOLDS_HTML) => Markup::MathText,
            _ if is(&["annotation-xml"]) => match html_annotation(tag, src, computed) {
                Some(true) => Markup::Html,
                Some(false) => Markup::Annotation,
                None => Markup::Foreign,
            },
            _ => Markup::Math,
        }
    }

    /// Whether the element `tag`, here, may hold HTML that doesn't end the `<svg>` or `<math>`.
    fn may_hold_html(self, tag: &Tag, src: &str, computed: bool) -> bool {
        let name = tag.name.text(src);
        let is = |names: &[&str]| names.iter().any(|n| name.eq_ignore_ascii_case(n));
        self != Markup::Math && self != Markup::Annotation && is(&SVG_HOLDS_HTML)
            || self != Markup::Svg
                && (is(&MATH_HOLDS_HTML)
                    || is(&["annotation-xml"]) && html_annotation(tag, src, computed) != Some(false))
    }
}

const SVG_HOLDS_HTML: [&str; 3] = ["foreignObject", "desc", "title"];
const MATH_HOLDS_HTML: [&str; 5] = ["mi", "mo", "mn", "ms", "mtext"];

/// Whether the `<svg>` or `<math>` around the element `tag` is over after it. `here`: where the
/// element is. `inner`: whether one of its children ended it, if they are written.
fn left_by(
    here: Markup,
    tag: &Tag,
    src: &str,
    computed: bool,
    written: Written,
    ns: &[NsEntry],
    mut inner: Left,
) -> Left {
    let has = |namespace, names: &[&str]| names.iter().any(|name| clause(ns, namespace, name).is_some());
    // Its children may not be written, or not all of them; or it is where their HTML ends.
    if has(TAL_NS, &["content"])
        || has(I18N_NS, &["translate"])
        || written != Written::Never && here.may_hold_html(tag, src, computed)
    {
        inner = inner.min(Left::Maybe);
    }
    let own = match (here.holds_html(), written) {
        (true, _) | (_, Written::Never) => Left::No,
        (false, Written::Maybe) => leaves_foreign_content(tag, src, computed).min(Left::Maybe),
        (false, Written::Always) => leaves_foreign_content(tag, src, computed),
    };
    let left = own.max(inner);
    if has(METAL_NS, &["use-macro", "extend-macro", "define-slot"]) {
        // The macro, or what fills the slot, may hold anything.
        return Left::Maybe;
    }
    // Neither may be written here; or it is in an inner `<svg>`, whose end tag may end the outer one
    // too (`<svg><foreignObject><svg><br/></svg>`).
    if here.holds_html()
        || has(TAL_NS, &["condition", "repeat", "case", "replace", "on-error"])
        || has(METAL_NS, &["define-macro", "fill-slot"])
        || has(I18N_NS, &["name"])
    {
        return left.min(Left::Maybe);
    }
    left
}

/// Whether a browser ends the `<svg>` or `<math>` at this start tag, an HTML element's.
fn leaves_foreign_content(tag: &Tag, src: &str, computed: bool) -> Left {
    #[rustfmt::skip]
    const HTML: [&str; 44] = [
        "b", "big", "blockquote", "body", "br", "center", "code", "dd", "div", "dl", "dt", "em", "embed", "h1",
        "h2", "h3", "h4", "h5", "h6", "head", "hr", "i", "img", "li", "listing", "menu", "meta", "nobr", "ol",
        "p", "pre", "ruby", "s", "small", "span", "strong", "strike", "sub", "sup", "table", "tt", "u", "ul",
        "var",
    ];
    let name = tag.name.text(src);
    if HTML.iter().any(|n| name.eq_ignore_ascii_case(n)) {
        return Left::Yes;
    }
    if !name.eq_ignore_ascii_case("font") {
        return Left::No;
    }
    // A `<font>` with one of its HTML attributes.
    let is_written = |attr| attribute(tag, src, attr).is_some();
    let may_be = |attr| tag.attrs.iter().any(|a| a.name.text(src).eq_ignore_ascii_case(attr));
    if !computed && ["color", "face", "size"].into_iter().any(is_written) {
        Left::Yes
    } else if computed || ["color", "face", "size"].into_iter().any(may_be) {
        Left::Maybe
    } else {
        Left::No
    }
}

/// The value of an attribute that is written as it is in the source (`${None}` removes one).
fn attribute<'s>(tag: &Tag, src: &'s str, name: &str) -> Option<&'s str> {
    let found = tag.attrs.iter().find(|a| a.name.text(src).eq_ignore_ascii_case(name))?;
    Some(found.value.text(src)).filter(|value| !value.contains('$'))
}

/// Whether an `<annotation-xml>` says its content is HTML; `None` if that can't be told.
fn html_annotation(tag: &Tag, src: &str, computed: bool) -> Option<bool> {
    let given = tag.attrs.iter().any(|a| a.name.text(src).eq_ignore_ascii_case("encoding"));
    if !given && !computed {
        return Some(false);
    }
    // An entity could spell either.
    let encoding = attribute(tag, src, "encoding").filter(|e| !computed && !e.contains('&'))?;
    Some(encoding.eq_ignore_ascii_case("text/html") || encoding.eq_ignore_ascii_case("application/xhtml+xml"))
}

/// Whether the text of an element with this tag name is not markup to a browser. It is in a
/// `<metal:style>` (which isn't written) or an `<x:script>` (an unknown element).
fn is_raw_text(tag: &str) -> bool {
    tag.eq_ignore_ascii_case("script") || tag.eq_ignore_ascii_case("style")
}

/// `computed`: its value comes from `tal:attributes` or a translation. `raw_text`: the tag is
/// inside a `<script>` or `<style>` of HTML.
fn delimiters(p: &Prepared, computed: bool, raw_text: bool) -> Delimiters<'_> {
    // A valueless attribute (`<input disabled>`) given a value by `tal:attributes` or a
    // translation is written as an added one is, `="..."`; Chameleon keeps its empty
    // `=` and quote and writes `disableddisabled` (malthe/chameleon#429).
    let valueless = p.eq.is_empty() && computed;
    // An unquoted value (`<a href=${x}>`) that is computed or translated is written
    // in double quotes. Chameleon writes it unquoted, so a space in it starts a new
    // attribute, and `s.replace('', '&#0;')` puts `&#0;` around each of its characters.
    // In a script the tag is usually in a string, `"<a href=${x}>"`, which quotes would end:
    // the script breaks, and the value runs as code. There it stays unquoted.
    let unquoted = !raw_text
        && !p.eq.is_empty()
        && p.quote.is_empty()
        && (computed || p.text.as_ref().is_some_and(|t| t.text.contains("${")));
    let eq = if valueless { "=" } else { &p.eq };
    let quote = if valueless || unquoted { "\"" } else { &p.quote };
    Delimiters { eq, quote, valueless, unquoted }
}

/// `decode_htmlentities(expr)` (a second decoding: TAL values are decoded once already).
fn decoded(expr: &Tok, surrogate_base: Option<u32>) -> Result<Tok> {
    let decoded = decode_htmlentities(&expr.text, surrogate_base).map_err(|e| entity_error(e, expr))?;
    Ok(expr.with_text(decoded.into_owned()))
}

/// The element before its wrappers.
#[allow(clippy::large_enum_variant)] // one at a time per open element
enum Shape {
    Macro(UseMacro),
    Tag {
        start: Start,
        end: Option<String>,
        content: Option<ContentSpec>,
        /// `i18n:translate` without `tal:content` / `tal:replace`.
        translate: Option<Tok>,
        replace: Option<ContentSpec>,
        omit: Omit,
        /// `omit is not True and namespace not in DROP_NS`.
        keep_tags: bool,
    },
}

impl Shape {
    /// The element with its children in it.
    fn into_node(self, body: Vec<Node>) -> Node {
        match self {
            Self::Macro(m) => Node::UseMacro(Box::new(m)),
            Self::Tag { start, end, content, translate, replace, omit, keep_tags } => {
                let mut content_node = Node::Sequence(body);
                if let Some(spec) = content {
                    content_node = content_node_of(spec, Some(content_node));
                }
                if let Some(clause) = translate {
                    content_node = Node::Translate { msgid: clause, body: Box::new(content_node) };
                }
                let mut node = if keep_tags {
                    let omit = if let Omit::Expr(v) = omit { Some(v) } else { None };
                    Node::Element(Box::new(Element { start, end, content: content_node, omit }))
                } else {
                    content_node
                };
                if let Some(spec) = replace {
                    node = content_node_of(spec, Some(node));
                }
                node
            }
        }
    }
}

/// What the TAL and i18n attributes wrap an element in.
struct Wrappers {
    define_slot: Option<Tok>,
    assigns: Vec<Assign>,
    attrs: AttrsId,
    /// The switch value and the case's.
    case: Option<(Value, Value)>,
    repeat: Option<Repeat>,
    condition: Option<Value>,
    switch: Option<Value>,
    domain: Option<Tok>,
    tx_context: Option<Tok>,
    target: Option<Value>,
}

impl Wrappers {
    /// `node` in its wrappers, innermost first, in `wrap` order.
    fn wrap(self, mut node: Node) -> Node {
        if let Some(target) = self.target {
            node = Node::Target { expr: target, body: Box::new(node) };
        }
        if let Some(name) = self.tx_context {
            node = Node::TxContext { name, body: Box::new(node) };
        }
        if let Some(name) = self.domain {
            node = Node::Domain { name, body: Box::new(node) };
        }
        if let Some(expr) = self.switch {
            node = Node::Switch { expr, body: Box::new(node) };
        }
        if let Some(mut r) = self.repeat {
            r.body = node;
            node = Node::Repeat(Box::new(r));
        }
        if let Some(expr) = self.condition {
            node = Node::Condition { expr, body: Box::new(node) };
        }
        if let Some((switch, expr)) = self.case {
            node = Node::Case { switch, expr, body: Box::new(node) };
        }
        node = Node::Define(Box::new(Define { attrs: self.attrs, assigns: self.assigns, body: node }));
        if let Some(name) = self.define_slot {
            node = Node::DefineSlot { name, body: Box::new(node) };
        }
        node
    }
}

fn content_node_of(spec: ContentSpec, default: Option<Node>) -> Node {
    Node::Content(Box::new(Content { expr: spec.expr, kind: spec.kind, translate: spec.translate, default }))
}

/// `_create_static_attributes`: name to text (or the `tal:attributes` expression).
fn static_attributes(prepared: &[Prepared]) -> Vec<(String, String)> {
    let mut attrs: Vec<(String, String)> = Vec::new();
    for p in prepared {
        let Some(name) = &p.name else { continue };
        let value = p.text.as_ref().or(p.expr.as_ref()).map(|t| t.text.clone()).unwrap_or_default();
        match attrs.iter_mut().find(|(n, _)| *n == name.text) {
            Some(entry) => entry.1 = value,
            None => attrs.push((name.text.clone(), value)),
        }
    }
    attrs
}

fn entity_error(e: EntityError, token: &Tok) -> BuildError {
    if e.surrogate {
        CompileError::unsupported(format!("A lone surrogate from an entity ({})", e.message), token)
    } else {
        CompileError::new(ErrorKind::Value, e.message, Tok::plain(""))
    }
}
