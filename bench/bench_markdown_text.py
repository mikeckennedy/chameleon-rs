"""The Markdown document `bench_markdown.py` and `bench_wheels.py` convert."""

SECTION = """\
## Section {n}: rendering *templates* fast

chameleon-rs compiles a template once and renders it from Rust. Here is a [link to the
docs](https://mkennedy.codes/docs/chameleon-rs/) and some `inline code`, plus **bold** and
~~struck~~ text. Autolinks work too: https://example.com/page?id={n}.

- First item with a [reference][ref{n}]
- Second item
  - Nested item with *emphasis*
- [x] A finished task
- [ ] An open task

| Engine | Render | Notes |
|---|---:|---|
| Chameleon | 2,835 ns | Python bytecode |
| chameleon-rs | 431 ns | native program |

```python
def render(page):
    return page(title='Hello', items=range({n}))
```

> A quote, with a footnote.[^{n}]

[ref{n}]: https://example.com/ref/{n}
[^{n}]: The footnote text for section {n}.

"""

DOCUMENT = ''.join(SECTION.format(n=n) for n in range(1, 8))
