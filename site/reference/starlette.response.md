# starlette.response()

Renders a template to an `HTMLResponse` (every keyword but `content_type` and `status_code` goes to the model, `mimetype` too, unlike in `@template`).

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/starlette.py#L566-L571)

``` python
starlette.response(
    template_file,
    content_type="text/html",
    status_code=200,
    **template_data,
)
```
