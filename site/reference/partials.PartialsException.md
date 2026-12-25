# partials.PartialsException

Raised when partials are configured or used incorrectly: registering a folder that does not exist, or rendering a partial from Python before any folder is configured. Errors from the templates themselves (`ValueError` for a missing file) propagate unchanged.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/partials.py#L81-L84)

``` python
partials.PartialsException()
```
