# PageTextTemplateFile

File-based text template whose `render()` returns `bytes` (UTF-8 by default).

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/template.py#L1033-L1053)

``` python
PageTextTemplateFile(
    filename,
    loader_class=TemplateLoader,
    package_name=None,
    search_path=None,
    **config,
)
```

Encoded with the template's `encoding` (UTF-8 by default), as Chameleon's does.
