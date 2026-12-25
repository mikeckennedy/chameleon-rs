# litestar.ChameleonEngine

Litestar's `TemplateEngineProtocol` for chameleon-rs templates: `TemplateConfig(engine=ChameleonEngine, directory='templates')`.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/litestar.py#L198-L315)

``` python
litestar.ChameleonEngine(
    directory=None,
    engine_instance=None,
    *,
    auto_reload=None,
    restricted_namespace=None,
    strict_names=None,
)
```

`directory`: the template folder (or a list of folders, searched in order). `engine_instance`: a [chameleon_rs.PageTemplateLoader](../reference/PageTemplateLoader.md#chameleon_rs.PageTemplateLoader) to use instead (or `ChameleonEngine.from_loader(loader)`). Neither: the templates come from the process-wide configuration ([chameleon_rs.configure](../reference/configure.md#chameleon_rs.configure) / [configure](../reference/configure.md#chameleon_rs.configure) in this module), looked up at each render (`TemplateConfig(engine=ChameleonEngine())`). `auto_reload` / `restricted_namespace` (with `directory`): the loader's options (`None`: Chameleon's defaults, `CHAMELEON_RELOAD` for reloading); pass an instance to set them (`TemplateConfig(engine=ChameleonEngine('templates', auto_reload=True))`). `strict_names` (with `directory`): whether `load:` in the templates finds only files in it (`None`: `CHAMELEON_STRICT_NAMES`, else yes).

Registers Litestar's `url_for`, `csrf_token` and `url_for_static_asset`, as its Jinja and Mako engines do.

## Attributes

| Name | Description |
|----|----|
| [loader](#chameleon_rs.litestar.ChameleonEngine.loader) | The `TemplateLoader` templates come from (the configured one when the engine was given neither a directory nor a loader). |

### loader

The `TemplateLoader` templates come from (the configured one when the engine was given neither a directory nor a loader).

`loader: TemplateLoader`

## Methods

| Name | Description |
|----|----|
| [from_loader()](#chameleon_rs.litestar.ChameleonEngine.from_loader) | An engine over an existing [chameleon_rs.PageTemplateLoader](../reference/PageTemplateLoader.md#chameleon_rs.PageTemplateLoader) (as Litestar's `JinjaTemplateEngine.from_environment`). |
| [get_template()](#chameleon_rs.litestar.ChameleonEngine.get_template) | The page template `template_name` (relative to the template folder). |
| [register_template_callable()](#chameleon_rs.litestar.ChameleonEngine.register_template_callable) | Makes `template_callable` a variable `key` of every template; called from a template, it receives the template's context first (`url_for(context, name)`). |
| [render_string()](#chameleon_rs.litestar.ChameleonEngine.render_string) | Renders a template given as a string (`Template(template_str=...)`) with `context` and the template callables, compiled with the loader's template options (`translate`, `restricted_namespace`, …), as Jinja's `from_string` uses its environment. Compiled templates are kept for reuse (up to 128, the oldest dropped first), per loader: a later [configure()](../reference/configure.md#chameleon_rs.configure) (a new loader) compiles them afresh. |

### from_loader()

An engine over an existing [chameleon_rs.PageTemplateLoader](../reference/PageTemplateLoader.md#chameleon_rs.PageTemplateLoader) (as Litestar's `JinjaTemplateEngine.from_environment`).

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/litestar.py#L245-L249)

``` python
from_loader(loader)
```

### get_template()

The page template `template_name` (relative to the template folder).

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/litestar.py#L263-L281)

``` python
get_template(template_name)
```

Raises Litestar's `TemplateNotFoundException` if no folder has it, or if the name could reach outside the folder (absolute, `..`, a backslash, a drive letter or a package spec), as Litestar's Jinja engine refuses such names.

### register_template_callable()

Makes `template_callable` a variable `key` of every template; called from a template, it receives the template's context first (`url_for(context, name)`).

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/litestar.py#L310-L315)

``` python
register_template_callable(
    key,
    template_callable,
)
```

### render_string()

Renders a template given as a string (`Template(template_str=...)`) with `context` and the template callables, compiled with the loader's template options (`translate`, `restricted_namespace`, …), as Jinja's `from_string` uses its environment. Compiled templates are kept for reuse (up to 128, the oldest dropped first), per loader: a later [configure()](../reference/configure.md#chameleon_rs.configure) (a new loader) compiles them afresh.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/litestar.py#L283-L308)

``` python
render_string(
    template_string,
    context,
)
```
