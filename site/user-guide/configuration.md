# Configuration

chameleon-rs has three layers of configuration:

1.  **[chameleon_rs.configure()](../reference/configure.md#chameleon_rs.configure)**: process-wide settings for templates loaded by name, used by [render_partial](../reference/render_partial.md#chameleon_rs.render_partial) and the framework integrations.
2.  **Template options**: keyword arguments to the template classes and [PageTemplateLoader](../reference/PageTemplateLoader.md#chameleon_rs.PageTemplateLoader), exactly as in Chameleon.
3.  **Environment variables**: Chameleon's `CHAMELEON_*` variables.

## `chameleon_rs.configure()`

``` python
import chameleon_rs

chameleon_rs.configure(
    template_folder='templates',
    auto_reload=False,
    restricted_namespace=True,
    strict_tags=True,
    builtins={'cache_id': build_cache_id},
    partial_search='caller',
    markdown=True,
    markdown_cache=1024,
)
```

| Option | Default | Meaning |
|----|----|----|
| `template_folder` | none, required on the first call | An existing directory. Partials and the framework integrations load templates by name from it. |
| `auto_reload` | `False` | Recompile a template when its file changes. For partials, each file is checked at most once per render. Use it in development only. |
| `restricted_namespace` | `True` | `False` allows attributes with other namespaces or prefixes, such as Alpine.js's `@click` or Vue's `v-on:click`. |
| `strict_tags` | `False` (or `CHAMELEON_STRICT_TAGS`) | `True` makes an unclosed element carrying template attributes a `ParseError` that points at it. Recommended. See [Catching unclosed tags](strict-tags.md). |
| `strict_names` | `True` (or `CHAMELEON_STRICT_NAMES`) | Templates come only from the template folder: a name given to the decorator APIs (`@template`, `render`, `response`, [ErrorPage](../reference/web.ErrorPage.md#chameleon_rs.web.ErrorPage)'s template), or a `load:` path in their templates, that ends up outside it is refused, with the same `ValueError` as a missing template. `load: ../shared/_layout.pt` inside the folder is fine. `False` allows any path, as the original libraries do. See [Security](security.md#template-names-from-requests). |
| [builtins](../reference/chameleon_rs.PageTemplate.builtins.md) | none | Names every template loaded by name can use without the view passing them, such as a helper function. See [Names in every template](#names-in-every-template). |
| `partial_search` | `'caller'` | Where [render_partial](../reference/render_partial.md#chameleon_rs.render_partial) looks: `'caller'` searches the template folder, then the calling template's search path and folders. `'registered'` searches the template folder only, as chameleon_partials does. See [Partials](partials.md#how-a-path-is-found). |
| `markdown` | none | The `markdown:` expression: `True` for the defaults, or a dict of profiles (prefix → options). `False` removes it. See [Markdown](markdown.md). |
| `markdown_cache` | `1024` | How many Markdown conversions to keep. `0` turns the cache off. |

How it behaves:

- **An option you leave out keeps its current value.** So `configure(partial_search='registered')` changes only the search mode. If partials and a framework module were given different folders, a call without `template_folder` leaves each where it is.
- **Every call applies.** There's no `cache_init` as in chameleon_partials, chameleon-flask and fastapi-chameleon, so a second call with a different folder takes effect.
- **It's safe with threads.** Each configuration is an immutable object that's swapped in whole, so a render running at the same time never sees half of one. Still, call it at startup, not per request.
- **[builtins](../reference/chameleon_rs.PageTemplate.builtins.md) replaces the earlier names whole.** `configure(builtins={})` removes them.
- **`partial_search` and the Markdown settings don't need a folder.** Every other option needs one, on the first call.
- It returns the settings in use: an object with an attribute for each folder option, for reading only, or `None` when no folder is configured yet (after only Markdown or `partial_search` settings). It raises [chameleon_rs.web.TemplateError](../reference/web.TemplateError.md#chameleon_rs.web.TemplateError) for a missing folder, or `ValueError` for an unknown `partial_search`, an invalid Markdown setting or an invalid [builtins](../reference/chameleon_rs.PageTemplate.builtins.md) name (`TypeError` for a setting of the wrong type). A call that raises changes nothing.

``` python
import chameleon_rs

settings = chameleon_rs.configure(template_folder=template_folder, auto_reload=True)
print(settings.auto_reload, settings.restricted_namespace)

# Leaving options out keeps them: auto_reload is still True.
settings = chameleon_rs.configure(partial_search='registered')
print(settings.auto_reload)
```

    True True
    True

For tests, [chameleon_rs.clear()](../reference/clear.md#chameleon_rs.clear) forgets all of it again. Each framework module and `chameleon_rs.partials` also has a `clear()`, which forgets only its own folder.

Starlette's [Templates()](../reference/starlette.Templates.md#chameleon_rs.starlette.Templates) and Litestar's [ChameleonEngine()](../reference/litestar.ChameleonEngine.md#chameleon_rs.litestar.ChameleonEngine) without a directory use this configuration too. Given a directory, they use their own options, not [builtins](../reference/chameleon_rs.PageTemplate.builtins.md) or the strict settings from here.

`chameleon_rs.flask.configure(..., app=app)` sets a configuration for one Flask or Quart app only. See [Flask and Quart](flask.md#one-configuration-per-app).

### Names in every template

Some names belong in every page: a cache-busting helper for static files, the site name, a date formatter. Instead of putting them in every view's model, give them to [configure()](../reference/configure.md#chameleon_rs.configure) once at startup with [builtins](../reference/chameleon_rs.PageTemplate.builtins.md). This is what Jinja's `env.globals` does.

    97

A template in the folder uses it like any other name:

``` html
<link rel="stylesheet"
      href="/static/css/site.css?cache_id=${cache_id('/static/css/site.css')}"/>
```

``` python
import hashlib

import chameleon_rs


def build_cache_id(path: str) -> str:
    # A real app hashes the file's contents, so browsers fetch it again only when it changes.
    return hashlib.md5(path.encode()).hexdigest()[:6]


chameleon_rs.configure(template_folder=template_folder, builtins={'cache_id': build_cache_id})

print(chameleon_rs.render_partial('page.pt').html_text)
```

    <link rel="stylesheet" href="/static/css/site.css?cache_id=4d5b6e"/>

- They reach every template loaded by name from the configured folder: the framework integrations' pages (`@template`, `render`, `response`), and the partials those pages call with [render_partial](../reference/render_partial.md#chameleon_rs.render_partial).
- A model key of the same name wins over a builtin, as for any template builtin.
- Names must be Python identifiers. `template`, `macros` and `nothing` are refused, since templates rely on their own, and so are `econtext`, `rcontext` and names starting with `__`. [render_partial](../reference/render_partial.md#chameleon_rs.render_partial) may be replaced.
- The dict is copied: change it later and nothing happens. Call `configure(builtins=...)` again instead. Templates compile again with the new names.
- With `chameleon_rs.flask.configure(app=app, builtins=...)`, the names are that app's only.

For templates you load yourself, the template option `extra_builtins` does the same: `PageTemplateLoader(folder, extra_builtins={'cache_id': build_cache_id})`.

## Template options

The template classes take Chameleon's options as keyword arguments, or as class attributes on a subclass. [PageTemplateLoader](../reference/PageTemplateLoader.md#chameleon_rs.PageTemplateLoader) passes any extra keyword arguments on to each template it loads.

``` python
from chameleon_rs import PageTemplateFile, PageTemplateLoader

page = PageTemplateFile('templates/home.pt', auto_reload=True, encoding='utf-8')
templates = PageTemplateLoader(['templates'], '.pt', restricted_namespace=False)
```

The common ones:

| Option | Default | Meaning |
|----|----|----|
| `auto_reload` | `False` (or `CHAMELEON_RELOAD`) | File templates recompile when their file changes. |
| `encoding` | none | Lets you pass encoded byte strings as values. |
| `translate` | none | The translation function for `i18n:` attributes: `translate(msgid, domain=None, mapping=None, default=None, context=None, target_language=None)`. |
| `boolean_attributes` | the HTML set, in HTML mode | Attributes rendered as `name="name"` for a true value and dropped for a false one. The default is Chameleon's XHTML 1.0 list; `chameleon_rs.template.HTML5_BOOLEAN_ATTRIBUTES` adds HTML5's (`required`, `autofocus`, …). |
| `strict` | `True` | Compile every expression up front. `False` only requires an expression to be valid when it's evaluated. |
| `restricted_namespace` | `True` | `False` passes unknown namespaces and prefixes through, for Alpine.js or Vue. |
| `strict_tags` | `False` (or `CHAMELEON_STRICT_TAGS`) | chameleon-rs only. An unclosed element carrying `tal:`, `metal:` or `i18n:` attributes is a `ParseError` at its start tag, instead of an error far away or none at all. See [Catching unclosed tags](strict-tags.md). |
| `concurrent` | `False` | chameleon-rs only. `render_async` renders [render_partial](../reference/render_partial.md#chameleon_rs.render_partial) calls with awaitable arguments concurrently. See [Async rendering](async.md). |
| `trim_attribute_space` | `False` | Strip extra whitespace between attributes. |
| `implicit_i18n_translate` | `False` | Mark the text in every element for translation. |
| `implicit_i18n_attributes` | empty | Attribute names (lowercase) to mark for translation. |
| `on_error_handler` | none | Called with the exception in a `tal:on-error` fallback. |
| `default_expression` | `'python'` | The expression type used when there's no prefix. |
| `extra_builtins` | empty | Extra names available in every template, as a dict. `configure(builtins=...)` sets it for templates loaded by name. |
| `keep_body` / `keep_source` | `False` | Keep the template's source text, or a readable dump of its compiled program. |

The rest are also accepted, as in Chameleon: `default_marker`, `value_repr`, `tokenizer`, `debug`, `enable_data_attributes`, `enable_comment_interpolation` and `expression_types`. File templates also take `search_path`, `package_name`, `loader_class` and `prepend_relative_search_path`.

Paths can be `pathlib.Path` objects (any `os.PathLike`) anywhere a path string works: the template's filename, a single search path or a list of them, and the name you look up in a loader. Chameleon accepts only strings here ([malthe/chameleon#342](https://github.com/malthe/chameleon/issues/342)).

``` python
from pathlib import Path

templates = PageTemplateLoader(Path(__file__).parent / 'templates', '.pt')
```

> **Note: `source` is a program dump, not Python**
>
> Chameleon compiles a template to a Python module, and `template.source` is that module's code. chameleon-rs compiles to a native program instead, so with `keep_source=True`, `source` holds a readable dump of the program. Nothing in Chameleon's own tests depends on it being Python.

## Environment variables

These are read once, when chameleon-rs is imported, as Chameleon reads them. The values `y`, `yes`, `t`, `true`, `on` and `1` (any case) count as true.

| Variable | Effect |
|----|----|
| `CHAMELEON_RELOAD` | The default for `auto_reload`: file templates reload when their file changes. |
| `CHAMELEON_EAGER` | File templates compile when they're created, not on first use. Handy in a test that checks every template in a project compiles. |
| `CHAMELEON_DEBUG` | Templates keep their body and a dump of their compiled program, and use a module loader in a temporary directory. |
| `CHAMELEON_STRICT_TAGS` | chameleon-rs only. The default for `strict_tags`, for [configure()](../reference/configure.md#chameleon_rs.configure) and every template: unclosed elements carrying template attributes are errors. See [Catching unclosed tags](strict-tags.md). |
| `CHAMELEON_STRICT_NAMES` | chameleon-rs only. The default for `strict_names`, on unless this is `0` (or `false`, `no`, `off`): templates come only from the template folder. It also covers [Templates](../reference/starlette.Templates.md#chameleon_rs.starlette.Templates), [ChameleonEngine](../reference/litestar.ChameleonEngine.md#chameleon_rs.litestar.ChameleonEngine) and `ChameleonTemplate`, and needs no [configure()](../reference/configure.md#chameleon_rs.configure) call. See [Security](security.md#template-names-from-requests). |
| `CHAMELEON_CONCURRENT_LIMIT` | chameleon-rs only. How many tasks one `render_async` starts at most for concurrent calls and partials (default 64). See [Async rendering](async.md#running-helpers-concurrently). |
| `CHAMELEON_CACHE` | A directory, which must exist. Chameleon writes the generated Python modules there. chameleon-rs checks the directory but doesn't write compiled programs to disk: compiling is fast enough not to need it. |

Unknown `CHAMELEON_*` variables are logged as warnings, as in Chameleon.
