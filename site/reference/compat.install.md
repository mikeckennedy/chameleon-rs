# compat.install()

Makes `import chameleon` (and its submodules) resolve to chameleon-rs and, with `integrations` (the default), `import chameleon_partials` / `import chameleon_flask` / `import fastapi_chameleon` / `import chameleon_robyn` to the built-ins (see the module docs). Modules already imported under these names are replaced, with a `RuntimeWarning` naming them (code that imported them keeps its references). Idempotent; returns the module now known as [chameleon](../reference/shadow.ShadowDifference.md#chameleon_rs.shadow.ShadowDifference.chameleon).

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/__init__.py#L127-L165)

``` python
compat.install(
    *,
    integrations=True,
)
```
