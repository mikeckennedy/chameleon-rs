# starlette.render()

Renders a template (path relative to the template folder) to a `str`.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/starlette.py#L568-L573)

``` python
starlette.render(
    template_file,
    **template_data,
)
```

Raises [chameleon_rs.web.TemplateError](../reference/web.TemplateError.md#chameleon_rs.web.TemplateError) if nothing is configured.
