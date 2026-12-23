# robyn.render()

Renders a template (path relative to the template folder) to a `str` (no response): for emails, middleware, error handlers.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/robyn.py#L462-L468)

``` python
robyn.render(
    template_file,
    **template_data,
)
```

Raises `ChameleonRobynException` if nothing is configured.
