#!/usr/bin/env bash
# Our Python suite against the built wheels, installed: `make test` and the matrix build with the quick
# `dev-opt` profile, and the wheels are fat LTO and profile-guided (their stack frames differ, for one).
#
#   scripts/test_wheels.sh WHEEL_DIR [PYTHON ...]     # default: all six; JOBS=3 at a time
#
# Tests this platform's wheels in WHEEL_DIR (from the release build's `release-files` artifact, or
# `make release-local`). Needs `make originals`. Logs and venvs: WORK, default ~/.cache/chameleon-rs-wheels.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
wheels=$(cd "${1:?the directory with the wheels}" && pwd)
shift
if [ $# = 0 ]; then set -- 3.12 3.13 3.14 3.14t 3.15 3.15t; fi
work=${WORK:-$HOME/.cache/chameleon-rs-wheels}
case $(uname -s) in Darwin) platform=macosx_11_0_arm64 ;; *) platform=manylinux_2_28_$(uname -m) ;; esac
export repo wheels work platform

one() {
    set -euo pipefail
    local dir=$work/$1 abi=cp${1/./}
    rm -rf "$dir"
    mkdir -p "$dir/tree"
    # Without python/: the tests must import the installed package.
    for part in tests bench scripts docs user_guide temp pyproject.toml README.md CHANGELOG.md; do ln -s "$repo/$part" "$dir/tree/$part"; done
    uv venv -q "$dir/venv" --python "$1"
    uv pip install -q --python "$dir/venv/bin/python" pytest hypothesis pydantic setuptools 'flask[async]>=3' 'quart>=0.20' \
        'fastapi>=0.115' httpx 'mistune>=3' 'litestar>=2.25,<3' setproctitle -e "$repo/temp/chameleon" -e "$repo/temp/chameleon_partials"
    uv pip install -q --python "$dir/venv/bin/python" --no-deps "$wheels"/chameleon_rs-*-"${abi%t}-$abi-$platform.whl"
    cd "$dir/tree"
    "$dir/venv/bin/python" -c 'import chameleon_rs, sys; assert "site-packages" in chameleon_rs.__file__, chameleon_rs.__file__'
    "$dir/venv/bin/python" -m pytest -q tests/python
}
export -f one
# A bash of its own: `set -e` does nothing in a function called where its status is tested.
cell() { local status=PASS; bash -c 'one "$1"' _ "$1" > "$work/$1.log" 2>&1 || status=FAIL; echo "$status  $1  $(tail -1 "$work/$1.log")"; [ $status = PASS ]; }
export -f cell
mkdir -p "$work"
printf '%s\n' "$@" | xargs -P "${JOBS:-3}" -I{} bash -c 'cell {}'
