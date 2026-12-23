# web.ErrorPage

Raised inside a decorated view to answer with an error page: the decorator renders `template_file` with `template_data` and `status_code`.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/web.py#L23-L38)

``` python
web.ErrorPage(
    template_file,
    status_code,
    message=None,
    template_data=None,
)
```
