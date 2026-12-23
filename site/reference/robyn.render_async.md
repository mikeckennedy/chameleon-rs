# robyn.render_async()

`render` as a coroutine: the template's `render_async`, which awaits awaitable values where the template uses them (see [PageTemplate.render_async](../reference/chameleon_rs.PageTemplate.render_async.md)).

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/robyn.py#L471-L474)

``` python
robyn.render_async(
    template_file,
    **template_data,
)
```
