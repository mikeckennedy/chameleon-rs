# Security

Templates are code: like Python source, they run with your application's rights, and an expression in one can do anything Python can. The data you render them with is what may come from users. This page says what chameleon-rs does with that data, where its protection stops, and what to do there. Everything here behaves exactly as in Chameleon unless it says otherwise.

## What's escaped

- **Text**: `${x}`, `tal:content="x"` and `tal:replace="x"` escape `&`, `<` and `>`.
- **Attribute values**: `title="${x}"` and `tal:attributes="title x"` also escape the attribute's own quote character (`"` as `&quot;`, `'` as `&#39;`).
- **`markdown:`**: in element content, raw HTML in the text is escaped and `javascript:`, `vbscript:`, `file:` and `data:` links are removed (`data:` images such as PNGs stay), unless a profile sets `raw_html='allow'`. In an attribute value the result is escaped like any string. For text from users, give a `heading_ids` profile a prefix, so headings can't take ids your page's scripts rely on. See [Markdown](markdown.md).

Nothing is escaped for `structure`, `structure:`, or an object with an `__html__` method (such as `Markup`). Use them only for markup you made or have already sanitized. Nor is anything escaped in a text template ([PageTextTemplate](../reference/PageTextTemplate.md#chameleon_rs.PageTextTemplate), [PageTextTemplateFile](../reference/PageTextTemplateFile.md#chameleon_rs.PageTextTemplateFile)), since it doesn't make HTML.

## Where escaping isn't enough

These are the HTML contexts where escaping `&`, `<`, `>` and the quote doesn't make data safe.

- **Attribute names from data.** `tal:attributes="attrs"` with a dictionary escapes the values but writes the keys as they are. A key such as `onclick="x" a` adds an attribute. Build attribute dictionaries from fixed names only.

- **Unquoted attributes, in Chameleon and in chameleon-rs up to 0.4.61.** In `<p title=${x}>`, a space in the value starts a new attribute (`a onmouseover=alert(1)`). Later versions write the value in double quotes, so it stays one attribute, except in a tag inside a `<script>` or `<style>` (see below). Quote attribute values anyway: a template that does is safe with either engine.

- **CDATA sections.** `<![CDATA[${x}]]>` is written unescaped. Keep data out of CDATA.

- **Inside `<script>` and `<style>`.** `${x}` there is HTML-escaped, which stops a `</script>` but not a quote: `var name = "${x}";` can be broken out of. Neither is a tag in a string safe, `"<a href=${x}>"`: a value with a space adds an attribute when the script puts the string in the page. If the tag comes from a slot or macro that is itself outside the `<script>`, chameleon-rs adds double quotes, which can end the string. Put the data in an attribute instead and read it from JavaScript:

  ``` html
  <div id="app" data-user="${user_json}"></div>
  ```

  where `user_json` is `json.dumps(...)` of what the script needs.

- **URLs.** `href="${url}"` is escaped, but a `javascript:` URL is still a script. Check the scheme of any URL that comes from users before you render it.

- **Translations.** The text a translation function returns is written as markup, as in Chameleon. Treat message catalogs like templates: only from sources you trust.

## Template names from requests

A name that comes from a request must never reach a lookup that accepts any path.

- **Safe with request data**: [render_partial](../reference/render_partial.md#chameleon_rs.render_partial), [chameleon_rs.starlette.Templates](../reference/starlette.Templates.md#chameleon_rs.starlette.Templates), [chameleon_rs.litestar.ChameleonEngine](../reference/litestar.ChameleonEngine.md#chameleon_rs.litestar.ChameleonEngine) and [chameleon_rs.robyn.ChameleonTemplate](../reference/robyn.ChameleonTemplate.md#chameleon_rs.robyn.ChameleonTemplate). They refuse names that leave their folder: absolute paths, `..` out of it, `package:path` specs, backslashes on the Jinja-style APIs. A refused name is "not found", like a missing file. The check is on the name, so a symlink that you put inside the folder is still followed, wherever it points (Jinja's `FileSystemLoader` does the same).
- **Names from code only**: the decorator APIs (`@template`, `render`, `response` in each integration), [PageTemplateLoader](../reference/PageTemplateLoader.md#chameleon_rs.PageTemplateLoader) and `load:` expressions. They accept `../` and absolute paths, as the original libraries and Chameleon do.
- **Opt in for the decorator APIs**: with `chameleon_rs.configure(strict_names=True)` (or `CHAMELEON_STRICT_NAMES=1`), the decorator APIs refuse the same names: absolute paths, `..` segments, backslashes, drive letters and `package:path` specs, a NUL, and surrounding whitespace. A refused name raises the `ValueError` a missing template raises (`Template not found: ...`), so existing `except` clauses still apply. It's off by default, as in the original libraries. chameleon-rs only.

The decorator APIs always keep one compiled template per file, however a name spells it (`./pages/a.pt`, `pages//a.pt`, an absolute path), and the names they remember for that are bounded, so `response(f'pages/{slug}.pt')` can't grow the template cache past one template per file. A name with no file behind it (a missing absolute path or package resource, which Chameleon's loader caches) isn't kept either. Without `strict_names` those names can still reach files outside the template folder, so turn it on if any part of a name comes from a request.

If a page is chosen by the request, map the request value to a name you wrote:

``` python
PAGES = {'about': 'pages/about.pt', 'team': 'pages/team.pt'}
template = PAGES.get(slug)  # None for anything else: a 404
```

## Render data

Keyword arguments to `render()` become names in the template, and they win over most built-in names: `len`, `str` and other Python builtins in expressions, and `translate`, `target_language` and `nothing`. (In `<?python ?>` code blocks, builtins can't be replaced.) So never pass a request's parameters straight in, as in `render(**request.args)`: a query string of `?nothing=x` would make `tal:condition="nothing"` true. Build the data in your view from named fields, with the names the template expects.

## Errors and logs

When a render fails, the error message lists the template's variables and their values, as in Chameleon: each string appears as it is, cut at about 50 characters. That text goes to your logs, so keep secrets (tokens, keys, passwords) out of the render data. None of the framework integrations put it in an HTTP response: you get the framework's own error page, unless its debug mode is on. Keep debug mode off in production, and don't render with secrets that the template doesn't need.

[Shadow mode](switching-from-chameleon.md#check-your-own-app-first-shadow-mode) logs up to 4 KB of the difference between the two engines' output, which can include users' data. It's meant for staging, and it's off unless you install it.

## Untrusted input size

chameleon-rs keeps the cost of a render in proportion to its input:

- Wide Markdown tables convert in linear time.
- The Markdown cache has a limit in entries and in bytes.
- A template nested too deeply to compile raises `RecursionError` instead of crashing the process.
- Markdown text longer than a profile's `max_length` (100,000 characters by default) raises `ValueError`: converting takes a few hundred bytes of memory per character: usually up to 25 MB at the default limit, and up to about 130 MB for text made to be expensive. Give visitors' text a profile with a smaller limit and `images=False`. See [Markdown](markdown.md#profile-options).
- Compiling, rendering and freeing a template are safe on threads with small stacks. (On Python 3.12 and 3.13, CPython's own parser can overflow a small stack, so there a long expression is compiled on a larger stack of its own. A custom expression type that parses Python itself doesn't get one: use it on threads with the default stack size there.)

A large input still costs time in proportion to its size, so limit the size of what users can submit (a comment's length, say) in your application, as you would anyway.
