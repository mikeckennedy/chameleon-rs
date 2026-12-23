# fastapi.response()

Renders a template to a `fastapi.Response`. (As in fastapi-chameleon, every keyword but `mimetype` and `status_code` goes to the model.)

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/fastapi.py#L236-L242)

``` python
fastapi.response(
    template_file,
    mimetype="text/html",
    status_code=200,
    **template_data,
)
```
