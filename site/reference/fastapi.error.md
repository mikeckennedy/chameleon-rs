# fastapi.error()

Ends the current `@template` view with an error page: `template_file` rendered with `template_data` and `status_code`, as `text/html`.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/fastapi.py#L346-L350)

``` python
fastapi.error(
    template_file,
    status_code=500,
    **template_data,
)
```
