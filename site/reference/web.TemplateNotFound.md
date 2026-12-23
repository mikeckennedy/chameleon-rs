# web.TemplateNotFound

No template of that name, or a name reaching outside the template folder: raised by [chameleon_rs.starlette.Templates](../reference/starlette.Templates.md#chameleon_rs.starlette.Templates) (the `Jinja2Templates` drop-in) and [chameleon_rs.robyn.ChameleonTemplate](../reference/robyn.ChameleonTemplate.md#chameleon_rs.robyn.ChameleonTemplate) (the `JinjaTemplate` drop-in), with the message `Template not found: {name}.`; code moving from Jinja catches it where it caught `jinja2.TemplateNotFound`. A `ValueError` (as Chameleon's loader raises) and a `LookupError`. [PageTemplateLoader](../reference/PageTemplateLoader.md#chameleon_rs.PageTemplateLoader) and the decorator APIs raise Chameleon's plain `ValueError`.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/web.py#L54-L61)

``` python
web.TemplateNotFound()
```
