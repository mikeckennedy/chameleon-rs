# configure()

Configures chameleon-rs for the whole process (partials, framework integrations, and Markdown).

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/_settings.py#L384-L492)

``` python
configure(
    template_folder=None,
    *,
    auto_reload=None,
    restricted_namespace=None,
    strict_tags=None,
    strict_names=None,
    builtins=None,
    partial_search=None,
    markdown=None,
    markdown_cache=None,
)
```

Sets where templates loaded by name live for [render_partial](../reference/render_partial.md#chameleon_rs.render_partial) and the framework integrations (`chameleon_rs.flask`, `chameleon_rs.starlette`, `chameleon_rs.fastapi`, `chameleon_rs.robyn`, `chameleon_rs.litestar`), and how they load.

`template_folder`: an existing directory. `auto_reload`: recompile a template when its file changes (checked at most once per file per render for partials). `restricted_namespace`: `False` allows attributes such as Alpine.js's `@click` (chameleon-flask's option). `strict_tags`: `True` makes an unclosed element carrying TAL, METAL or i18n attributes a `ParseError` at its start tag (default: `CHAMELEON_STRICT_TAGS`, else off). `strict_names`: on by default, templates come only from the template folder (or another configured one). A name given to the integrations' decorator and module APIs (`@template`, `render`, `response`, `ErrorPage.template_file`), or a `load:` path in one of their templates or partials, that ends up outside it raises the loader's `ValueError('Template not found: ...')`, as for a missing file, and so does a package spec (`pkg:page.pt`). `load: ../shared/layout.pt` from a subfolder is fine. `False` (or `CHAMELEON_STRICT_NAMES=0`) allows any path, as the original libraries do. [builtins](../reference/chameleon_rs.PageTemplate.builtins.md): names every template loaded by name can use (pages and partials), as Chameleon's `extra_builtins`: `{'cache_id': build_cache_id}` makes `${cache_id(path)}` work without each view passing it. A model key of the same name wins. A new value replaces the old one whole (`{}` removes them); templates compile again with it. Names must be Python identifiers, and not `template`, `macros`, `nothing`, `econtext`, `rcontext` or start with `__`. `partial_search`: `'caller'` (the default: partials are looked for in the template folder, then on the calling template's search path, then in its folder and each folder above it, never outside its template tree) or `'registered'` (chameleon_partials' lookup: the template folder only, a path not there being an error). `markdown`: the `markdown:` expression types, `True` for `markdown:` with the defaults or a dict of profiles (prefix -\> options, see the docs), `False` for none; it applies to templates compiled afterwards. `markdown_cache`: how many conversions to keep (`0`: no cache).

A setting left out keeps its current value (its own, in a module or for partials configured with another folder); the first call that sets the folder's settings must give the folder (`partial_search` and the Markdown settings don't need one). Applies every time it is called (there is no `cache_init`).

Raises [chameleon_rs.web.TemplateError](../reference/web.TemplateError.md#chameleon_rs.web.TemplateError) for a missing folder, `ValueError` for an unknown `partial_search`, an invalid Markdown setting or an invalid or reserved builtin name, `TypeError` for a Markdown or [builtins](../reference/chameleon_rs.PageTemplate.builtins.md) setting of the wrong type (nothing changes then).
