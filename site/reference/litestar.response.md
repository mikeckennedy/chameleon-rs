# litestar.response()

Renders a template into a `litestar.Response` (every keyword but `content_type` and `status_code` is the model). `status_code=None`: the route's (200, 201 for `@post`).

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/litestar.py#L674-L679)

``` python
litestar.response(
    template_file,
    content_type="text/html",
    status_code=None,
    **template_data,
)
```
