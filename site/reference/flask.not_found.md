# flask.not_found()

Ends the current `@template` view with a 404 page: `template_file` (`errors/404.pt` by default; `four04template_file=` is chameleon-flask's name for it) rendered with `template_data`, as `text/html`.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/flask.py#L412-L427)

``` python
flask.not_found(
    template_file=None,
    *,
    four04template_file=None,
    **template_data,
)
```

Raises [FlaskChameleonNotFoundException](../reference/flask.FlaskChameleonNotFoundException.md#chameleon_rs.flask.FlaskChameleonNotFoundException) (a [chameleon_rs.web.NotFound](../reference/web.NotFound.md#chameleon_rs.web.NotFound)), which the decorator turns into the response.
