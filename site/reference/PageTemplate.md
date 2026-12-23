# PageTemplate

Constructor for the page template language, rendered by the Rust VM.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/template.py#L587-L864)

``` python
PageTemplate(
    body,
    **config,
)
```

Takes a string input as the only positional argument::

template = PageTemplate("

Hello, \${name}.

")

Output is of type `str`. See the module docs for the configuration keywords.

Every template has the builtin `render_partial(path, **kwargs)` (D10, see `chameleon_rs.partials`), which a render keyword or `extra_builtins` entry of the same name overrides.

## Attributes

| Name | Description |
|----|----|
| [builtins](chameleon_rs.PageTemplate.builtins.md) | The template builtins: names every expression can use (overridden by render keywords). |
| [engine](chameleon_rs.PageTemplate.engine.md) | Chameleon's expression engine factory for this template's expression types. |
| [expression_parser](chameleon_rs.PageTemplate.expression_parser.md) | Chameleon's parser for this template's `expression_types` and `default_expression`. |
| [include](chameleon_rs.PageTemplate.include.md) | The whole template as a macro (`metal:use-macro="template"`). |

## Functions

| Name | Description |
|----|----|
| [render()](chameleon_rs.PageTemplate.render.md) | Render template to string. |
| [render_async()](chameleon_rs.PageTemplate.render_async.md) | Render template to string, awaiting awaitable values (D9). |
