# Kitewing lane

`make test-kitewing` runs this folder in a venv per Kitewing interpreter (3.15t, 3.14, 3.14t), with Kitewing installed from a local wheel. Kitewing is private until its launch: this lane, `chameleon_rs/kitewing.py` and everything that names Kitewing stay on the `kitewing-adapter` branch, out of PyPI, the docs site and the changelog on `main`.

- `test_template_contract.py`, `template_engines.py`, `contract_templates/fake/` and `contract_templates/chameleon/`: Kitewing's template contract suite, vendored unmodified from Kitewing at commit `6e64fe6` (branch `phase-4-templates`, "014-7"), where Kitewing took in this engine's fixtures and its `chameleon()` entry. `contract_templates/chameleon/` holds this engine's six fixtures (and the partial `with_partial` renders), the same templates as the fake's in Chameleon syntax.
- `conftest.py`: the `unkept_log` fixture the suite uses, copied unmodified from Kitewing's own `tests/conftest.py` at the same commit.
- `test_chameleon_kitewing.py`: chameleon-rs's own tests of the adapter, for the duties the shared suite has no case for yet.

## Kitewing's wheels

Build one wheel per interpreter from a clean export of the pinned commit (not a working tree), into `temp/kitewing-wheels` (or point `KITEWING_WHEELS` at another folder):

```bash
git -C <kitewing checkout> archive 6e64fe6 | tar -x -C temp/kitewing-src
cd temp/kitewing-src
for PY in python3.14 python3.14t python3.15t; do
    PYO3_PYTHON="$(which $PY)" CARGO_TARGET_DIR=target/wheel-chameleon \
        nice -n 10 maturin build --release -i "$(which $PY)" -o ../kitewing-wheels
done
```

`PYO3_PYTHON` must be set: Kitewing's `.cargo/config.toml` otherwise points PyO3 at its own `venv/`.
