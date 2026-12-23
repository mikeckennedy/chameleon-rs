# web.NotFound

Raised by `not_found()`: the decorator renders `template_file` (`errors/404.pt` by default) with status 404.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/web.py#L42-L52)

``` python
web.NotFound(
    message=None,
    template_file="errors/404.pt",
    template_data=None,
)
```
