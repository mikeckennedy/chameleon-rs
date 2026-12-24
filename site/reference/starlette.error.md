# starlette.error()

Ends the current `@template` endpoint with an error page: `template_file` rendered with `template_data` and `status_code`, as `text/html`.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/starlette.py#L647-L652)

``` python
starlette.error(
    template_file,
    status_code=500,
    **template_data,
)
```

Raises [chameleon_rs.web.ErrorPage](../reference/web.ErrorPage.md#chameleon_rs.web.ErrorPage), which the decorator turns into the response.
