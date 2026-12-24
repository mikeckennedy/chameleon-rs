# flask.response()

Renders a template to a `flask.Response`. (Unlike `@template`, `mimetype` is not a keyword here: as in chameleon-flask, every other keyword goes to the model.)

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/flask.py#L313-L322)

``` python
flask.response(
    template_file,
    content_type="text/html",
    status_code=200,
    **template_data,
)
```
