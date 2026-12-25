# What 1.x promises

From 1.0 on, code and templates that work on one 1.x release work on every later one, apart from the few cases below. This page says what that covers, and what it leaves out.

## What stays the same

- **The Python API.** No public name, argument, default or exception type is removed or changes its meaning. Public is:
  - every name in a module's `__all__`, and whatever else this guide and the [API reference](../reference/index.md) describe;
  - Chameleon's own names in the modules a program uses: `config`, `exc`, `i18n`, `loader`, `tal`, `tales`, `template`, `types`, `utils`, `zpt.loader` and `zpt.template`.
- **The settings.** [configure()](../reference/configure.md#chameleon_rs.configure)'s options, the template options and the `CHAMELEON_*` variables keep their names, meanings and defaults.
- **What templates render.** The output is Chameleon's, byte for byte, apart from the [known differences](compatibility.md#known-differences). A new difference is a bug.
- **No dependencies.** The package needs only Python. A feature that needs more is an extra you choose to install.

New names and new optional arguments may be added. The functions that take template variables as keyword arguments (`render()`, `response()`, `error()`, [render_partial()](../reference/render_partial.md#chameleon_rs.render_partial) and the others like them) get no new arguments, since one would take the variable of that name away from your templates.

A change that breaks one of these waits for 2.0.

## What may change in a 1.x release

Each of these gets a changelog entry:

- **Bug fixes.** When Chameleon fixes a bug, chameleon-rs may follow. Where chameleon-rs differs from Chameleon by mistake, or Chameleon's output is clearly broken, a fix changes what a template that met the bug renders.
- **Security fixes**, including lower default limits, when there is no safe way to keep the old behaviour. 1.1.63 made one: `strict_names` is on by default, so templates come only from the [template folder](security.md#template-names-from-requests).
- **Supported versions of Python and of the web frameworks.** New ones are added. A Python that no longer gets security fixes may be dropped, and so may a framework version that its own project has replaced. When a new major version of a framework (or any version of one still at 0.x, as Robyn is) changes what an integration is built on, the integration changes with it.
- **The platforms with ready-made wheels.** Anywhere else, the package builds from source.

## What isn't promised

- **`offload=True`** is experimental: it may change or go.
- **The wording of error messages.** The exception types are promised, their text isn't.
- **The exact HTML of unusual Markdown.** `markdown:` follows CommonMark and GitHub's extensions, but a new version of the converter may treat a corner case differently.
- **Speed and memory figures.** They describe one version on one machine.
- **Internals:** any name that "The Python API" above doesn't cover, any module, name or class member that starts with an underscore (Chameleon's too), and what `template.source` contains. Also Chameleon's parser and code generator, which are here for libraries that import them: `astutil`, `codegen` (but for `template`, which [custom expression types](../language/expressions.md#custom-expression-types) use), `compiler`, `metal`, `namespaces`, `parser` and `tokenize`.

## Version numbers

Versions are `MAJOR.MINOR.BUILD`. MAJOR goes up for a breaking change, MINOR for new features or changed behaviour. BUILD goes up by one with every release and never goes back to zero: after 1.0.62 comes 1.0.63 or 1.1.63. To get fixes but no breaking change, ask for `chameleon-rs>=1.0.62,<2`.
