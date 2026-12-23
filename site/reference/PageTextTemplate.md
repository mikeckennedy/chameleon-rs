# PageTextTemplate

Text-based template class: only `${...}` interpolation, no markup, nothing escaped.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/template.py#L1022-L1030)

``` python
PageTextTemplate(
    body,
    **config,
)
```

Takes a non-XML input::

template = PageTextTemplate("Hello, \${name}.")
