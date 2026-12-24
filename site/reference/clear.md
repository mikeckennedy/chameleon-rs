# clear()

Forgets everything [configure()](../reference/configure.md#chameleon_rs.configure) set, in every framework module and for [render_partial](../reference/render_partial.md#chameleon_rs.render_partial): folders and their settings, `partial_search` and the Markdown settings, as when the process started. For tests, which can call it between two configurations. A configuration stored in one Flask or Quart app (`chameleon_rs.flask.configure(app=...)`) stays with that app.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/_settings.py#L490-L502)

``` python
clear()
```
