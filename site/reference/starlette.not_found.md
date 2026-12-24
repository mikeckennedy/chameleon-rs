# starlette.not_found()

Ends the current `@template` endpoint with a 404 page: `template_file` rendered with `template_data`, as `text/html`.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/starlette.py#L639-L644)

``` python
starlette.not_found(
    template_file="errors/404.pt",
    **template_data,
)
```

Raises [chameleon_rs.web.NotFound](../reference/web.NotFound.md#chameleon_rs.web.NotFound), which the decorator turns into the response.
