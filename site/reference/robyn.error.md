# robyn.error()

Ends the current `@template` handler with an error page: `template_file` rendered as `text/html` with `message` (`'The URL resulted in an error.'`), `template_data` and `status_code`.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/robyn.py#L562-L567)

``` python
robyn.error(
    template_file,
    status_code=500,
    **template_data,
)
```
