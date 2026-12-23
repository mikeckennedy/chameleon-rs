# PageTextTemplateFile

File-based text template whose `render()` returns `bytes`, as Chameleon's does.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/template.py#L1002-L1022)

``` python
PageTextTemplateFile(
    filename,
    loader_class=TemplateLoader,
    package_name=None,
    search_path=None,
    **config,
)
```

They are encoded with the template's `encoding`, UTF-8 by default.
