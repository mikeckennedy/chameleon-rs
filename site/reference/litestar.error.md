# litestar.error()

Ends the current `@template` handler with an error page: `template_file` rendered with `template_data` and `status_code`, as `text/html`.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/litestar.py#L760-L765)

``` python
litestar.error(
    template_file,
    status_code=500,
    **template_data,
)
```

Raises [chameleon_rs.web.ErrorPage](../reference/web.ErrorPage.md#chameleon_rs.web.ErrorPage), which the decorator turns into the response.
