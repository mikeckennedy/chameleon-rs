# PageTemplateLoader

Loads and caches page templates from one or more directories by filename (`loader['page.pt']`).

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/loader.py#L16-L58)

``` python
PageTemplateLoader(
    search_path=None,
    default_extension=None,
    *,
    formats=None,
    **kwargs,
)
```

Accepts a single directory path (`str` or `os.PathLike`) or an iterable of paths as `search_path`, and passes extra keyword arguments (such as `auto_reload` or `strict_tags`) to each template it constructs.

## Methods

| Name | Description |
|----|----|
| [load()](#chameleon_rs.PageTemplateLoader.load) | Load and return a template file. |

### load()

Load and return a template file.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/loader.py#L46-L56)

``` python
load(
    filename,
    format=None,
)
```

The `format` parameter determines which class will parse the file. Valid options are `xml` and `text`.
