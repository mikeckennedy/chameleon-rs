# PageTemplate.render()

Render template to string.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/template.py#L919-L931)

``` python
PageTemplate.render(
    encoding=None,
    **kw,
)
```

If provided, the `encoding` argument overrides the template default value. Additional keyword arguments are passed as template variables; `translate` overrides the template's translation function and `target_language` is the language passed to it when no `i18n:target` applies.
