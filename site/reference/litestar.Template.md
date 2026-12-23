# litestar.Template

Litestar's [Template](../reference/litestar.Template.md#chameleon_rs.litestar.Template) response, served as `text/html` when Litestar cannot guess the media type from the template's name (`.pt`, which Litestar serves as `text/plain`). An explicit `media_type` (here or on the route handler) wins, and names Litestar can guess (`.html`, `.xml`, `.txt`) keep their type.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/litestar.py#L328-L363)

``` python
litestar.Template()
```
