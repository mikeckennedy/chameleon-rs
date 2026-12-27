# robyn.render()

Renders a template (path relative to the template folder) to a `str` (no response): for emails, middleware, error handlers.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/robyn.py#L446-L452)

``` python
robyn.render(
    template_file,
    **template_data,
)
```

Raises [ChameleonRobynException](../reference/robyn.ChameleonRobynException.md#chameleon_rs.robyn.ChameleonRobynException) if nothing is configured.
