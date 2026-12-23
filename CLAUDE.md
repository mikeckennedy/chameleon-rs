# chameleon-rs

A Rust re-implementation of Python's Chameleon page template engine, shipped as the Python
package `chameleon-rs` (import `chameleon_rs`). Goal: drop-in compatible with Chameleon
(95%+ of its test suite, byte-identical output on real sites) and much faster.

- Decisions: `docs/architecture.md`. Build plan and completed phases: `docs/plan.md`. Current plans (`plans/01-upstream-bugs.md`, `plans/02-zope-integration.md`, `plans/03-release-1.0.md`): `plans/`. Historical feature notes: `docs/vision.md`.
- Reference implementation: `temp/chameleon` (gitignored clone of malthe/chameleon at
  `40f8403`, installed editable in `venv`). When behavior is unclear, read it and run it.
- Chameleon's test suite is vendored unmodified in `tests/upstream/chameleon_tests`. Never
  edit those files; adapt the harness (`tests/upstream/conftest.py`) instead.

## Layout

- `crates/chameleon-core`: pure Rust, no Python. Tokenizer, parser, program builder,
  compiler, VM (generic over a `Runtime` trait), escaping, output buffer.
- `crates/chameleon-py`: the PyO3 extension `chameleon_rs._native`; the only crate that
  touches Python.
- `python/chameleon_rs`: public API classes, compat modules, exception formatting.
- `docs-source/`: what the docs site is built from (`index.qmd`, `user_guide/`, `language/`, `recipes/`, `assets/`,
  `skill_extra_body.md`). `great-docs.yml` stays at the root, and `scripts/great_docs_build.py` points Great Docs at
  the folder. `site/` is the built site, committed because the server deploys it: never move it. `docs/` holds
  design notes.
- `bench/`: Chameleon baseline benchmarks; re-run against both engines when rendering changes.

## Commands

- `make dev`: clone the reference Chameleon and chameleon_partials into `temp/` at the pinned
  commits, install them and the dev tools into `venv`, then build the extension.
- `make build`: `maturin develop` with the quick `dev-opt` profile (use `build-release` for
  benchmarks, `build-profiling` for py-spy / Instruments).
- `make lint`: rustfmt, clippy pedantic with `-D warnings`, cargo-deny, ruff, ty (zero
  diagnostics; ty is pinned).
- `make test`: cargo tests, our pytest suite, the upstream suite on both engines, and the Robyn
  tests (`test-robyn`, a 3.14 venv where the main venv has no Robyn wheel).
- `make test-upstream-rust`: the upstream suite against chameleon_rs (the compatibility score).
- `make test-integration`: fastapi-chameleon, chameleon-flask, chameleon-robyn, chameleon_partials,
  litestar-chameleon, pyramid_chameleon and z3c.pt (Zope/Plone), unmodified, on chameleon_rs via `compat.install()`,
  plus the first four again against the built-in modules (`chameleon_rs.fastapi`, `.flask`, `.robyn`, `.partials`).
- `make bench`: baseline benchmarks.
- `make docs`: build the Great Docs documentation site into `site/` (`make docs-serve` to preview).
- `make release-check`: everything to run before a release (no GitHub workflow runs tests on a push
  or pull request); `make test-matrix` on the mini covers the other Pythons and Linux.
- Releases: `docs/releasing.md`. Pushing `release` builds on GitHub, pushing a `v*` tag publishes to
  PyPI (irreversible: only when Michael says so). `make release-local` builds macOS/Linux wheels and
  the sdist into `dist/`, the fallback.

## Conventions

- Rust edition 2024, `unsafe_code = "forbid"`, no `unwrap()` outside tests, `thiserror` for
  error types. Visibility `pub(crate)` unless it is real API.
- Files that port Chameleon logic start with a comment naming the source file and noting it
  was modified (license requirement).
- Positions shown to Python users are code-point offsets, not byte offsets.
- The public API is frozen for 1.x (`docs-source/user_guide/stability.qmd`, `tests/python/test_public_api.py`):
  add names and optional arguments, never remove or change one.
- Default behavior must match Chameleon exactly; new capabilities (async, concurrency) are
  opt-in.
- No runtime Python dependencies, ever: the package imports only the standard library and must
  not require stock Chameleon (compat vendors what it needs). Rust crates compile into the wheel;
  optional features go behind an extra, never a default dependency.
- Run `make lint test` before calling a change done, and report the real result.
