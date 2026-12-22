#!/bin/bash
# Builds one Linux wheel inside a PyPA manylinux image, from the repository root (`docker run`,
# by scripts/local_release.sh and .github/workflows/release-build.yml):
# rustup with the toolchain pinned in rust-toolchain.toml, maturin from the hash-pinned
# scripts/release-requirements.txt, then scripts/pgo_wheel.py for the image's interpreter.
#
#   scripts/linux_wheel.sh <python: 3.14t> <rust target> <compatibility: manylinux_2_28>
set -euo pipefail

version=$1
target=$2
compatibility=$3

# The image's own interpreter, by its ABI directory (3.14t -> /opt/python/cp314-cp314t).
abi=$(echo "$version" | sed -E 's/^3\.([0-9]+)(t?)$/cp3\1-cp3\1\2/')
python="/opt/python/$abi/bin/python"
test -x "$python" || { echo "linux_wheel: no $python in this image" >&2; exit 1; }

curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal --default-toolchain none
export PATH="$HOME/.cargo/bin:$PATH"
rustup toolchain install   # the one rust-toolchain.toml names

tools=/tmp/release-tools
/opt/python/cp313-cp313/bin/python -m venv "$tools"
"$tools/bin/python" -m pip install -q --require-hashes -r scripts/release-requirements.txt

"$tools/bin/python" scripts/pgo_wheel.py --python "$python" --target "$target" \
    --maturin "$tools/bin/maturin" --out dist -- --compatibility "$compatibility"
