# fastapi.not_found()

Ends the current `@template` view with a 404 page: `template_file` (`errors/404.pt` by default; `four04template_file=` is fastapi-chameleon's name for it) rendered with `template_data`, as `text/html`.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/fastapi.py#L316-L331)

``` python
fastapi.not_found(
    template_file=None,
    *,
    four04template_file=None,
    **template_data,
)
```

Raises [FastAPIChameleonNotFoundException](../reference/fastapi.FastAPIChameleonNotFoundException.md#chameleon_rs.fastapi.FastAPIChameleonNotFoundException) (a [chameleon_rs.web.NotFound](../reference/web.NotFound.md#chameleon_rs.web.NotFound)), which the decorator turns into the response.
