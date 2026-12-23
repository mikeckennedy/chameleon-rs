# partials.HTML

Rendered markup, as [render_partial](../reference/render_partial.md#chameleon_rs.render_partial) returns it from Python: `__html__` gives the text (`html_text`), so a template inserts it without escaping.

Usage

[Source](https://github.com/mikeckennedy/chameleon-rs/blob/main/python/chameleon_rs/partials.py#L71-L81)

``` python
partials.HTML(html_text)
```
