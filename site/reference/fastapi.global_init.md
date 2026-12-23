# fastapi.global_init()

fastapi-chameleon's setup call: configures the views' templates only (partials keep their own folder, from [register_extensions](../reference/partials.register_extensions.md#chameleon_rs.partials.register_extensions)). With `cache_init` (the default) a call after the views' folder is configured does nothing. `app`: check that app's views when it starts, as `configure(app=...)` does (`check_order=False` turns the check off).

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/fastapi.py#L173-L190)

``` python
fastapi.global_init(
    template_folder,
    auto_reload=False,
    cache_init=True,
    restricted_namespace=True,
    *,
    app=None,
    check_order=True,
)
```

Raises [FastAPIChameleonException](../reference/fastapi.FastAPIChameleonException.md#chameleon_rs.fastapi.FastAPIChameleonException) if the folder is missing or not a directory.
