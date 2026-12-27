# robyn.response()

Renders a template into a `robyn.Response` with `Content-Type: {content_type}; charset=utf-8` (`content_type` alone if it names a charset). As in chameleon-robyn, every other keyword goes to the model.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/robyn.py#L461-L468)

``` python
robyn.response(
    template_file,
    content_type="text/html",
    status_code=200,
    **template_data,
)
```
