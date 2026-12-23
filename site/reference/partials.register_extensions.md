# partials.register_extensions()

chameleon_partials' setup call: configures the folder [render_partial](../reference/render_partial.md#chameleon_rs.render_partial) uses (only that; [chameleon_rs.configure](../reference/configure.md#chameleon_rs.configure) also configures the framework integrations). A second call is ignored unless `cache_init` is false. Raises [PartialsException](../reference/partials.PartialsException.md#chameleon_rs.partials.PartialsException) for a missing folder.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/partials.py#L128-L136)

``` python
partials.register_extensions(
    template_folder,
    auto_reload=False,
    cache_init=True,
)
```
