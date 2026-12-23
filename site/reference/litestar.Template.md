# litestar.Template

Litestar's [Template](../reference/litestar.Template.md#chameleon_rs.litestar.Template) response, served as `text/html` when the template's name doesn't say otherwise (`.pt`, which Litestar serves as `text/plain`, or as whatever the system's MIME table calls it). An explicit `media_type` (here or on the route handler) wins, and names Litestar can guess (`.html`, `.xml`, `.txt`) keep their type.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/litestar.py#L330-L365)

``` python
litestar.Template()
```
