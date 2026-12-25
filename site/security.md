# Security Policy

## Reporting a vulnerability

Please report it privately, not in a public issue: [open a private report](https://github.com/mikeckennedy/chameleon-rs/security/advisories/new) (in the repository, *Security*, then *Report a vulnerability*). Include a template, the data it is rendered with, and what happens. You'll get an answer there, and credit in the changelog if you'd like it.

Security fixes go into a new release of the latest version. Older versions don't get fixes of their own.

## What counts

**Templates are trusted, like your Python code.** A template can run any Python by design, so what a template's author can do with it isn't a vulnerability. Never build template source from user input.

**The data a template renders is not trusted.** These are vulnerabilities, for example:

- a value that comes out unescaped, or adds a tag or an attribute, where it should be escaped;
- `markdown:` output with a script, an unsafe link or raw HTML, when the profile doesn't allow it;
- a render or a Markdown conversion that crashes the process, or takes far more time or memory than the size of its data explains;
- a template name or a `load:` path that reaches outside the template folder, through [render_partial()](./reference/render_partial.md#chameleon_rs.render_partial) or the integrations (unless `strict_names` is off).

These aren't, because they work as documented (and as in Chameleon): the cases the security guide lists under [Where escaping isn't enough](https://mkennedy.codes/docs/chameleon-rs/user-guide/security.html#where-escaping-isnt-enough), `structure:` and objects with an `__html__` method, text templates ([PageTextTemplate](./reference/PageTextTemplate.md#chameleon_rs.PageTextTemplate)), and a template name that your code builds from a request with `strict_names` off.

The [security guide](https://mkennedy.codes/docs/chameleon-rs/user-guide/security.html) says how to use the package safely.

If the same problem exists in [Chameleon](https://github.com/malthe/chameleon) itself, say so if you know: we'll work out with its maintainers when to publish.
