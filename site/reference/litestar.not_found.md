# litestar.not_found()

Ends the current `@template` handler with a 404 page: `template_file` rendered with `template_data`, as `text/html`.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/litestar.py#L752-L757)

``` python
litestar.not_found(
    template_file="errors/404.pt",
    **template_data,
)
```

Raises [chameleon_rs.web.NotFound](../reference/web.NotFound.md#chameleon_rs.web.NotFound), which the decorator turns into the response.
