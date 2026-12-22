#!/usr/bin/env bash
# The test matrix (`make test-matrix`): our suite and Chameleon's, on every Python we ship for,
# on this Mac and in Linux containers. GitHub runs nothing on a push (plans/03-release-1.0.md),
# and `make test` covers one Python on one platform, so this runs before a release and after a
# change that could behave differently elsewhere. It belongs on the Mac mini.
#
#   scripts/test_matrix.sh [REF]       # a commit or branch of this checkout; default HEAD
#
#   PLATFORMS="macos linux"            macos: this machine; linux: manylinux_2_28 of its architecture;
#                                      linux-x86_64: the x86_64 image, emulated on Apple silicon (slow,
#                                      and its timing tests mean little)
#   PYTHONS="3.12 3.13 3.14 3.14t 3.15 3.15t"
#   RUST_PYTHON=3.15t                  the cell that also runs the Rust tests; default: the last of PYTHONS
#   JOBS=3                             cells at a time; the suite has timing tests, so leave cores free
#   WORK=~/.cache/chameleon-rs-matrix  clones, venvs, build output and logs; kept between runs
#
# Each cell is a clone of REF (uncommitted changes aren't tested), a new venv, `make dev`, then
# the Python suite and Chameleon's suite on both engines; one cell per platform also runs the
# Rust tests, and the 3.14 cells the integration suites. A cell checks that it has exactly REF's files before it builds. The run fails
# unless every cell ran and passed. Logs: $WORK/logs/<cell>.log.
set -euo pipefail

repo=$(cd "$(dirname "$0")/.." && pwd)
ref=${1:-HEAD}
sha=$(git -C "$repo" rev-parse --verify "$ref^{commit}")
platforms=${PLATFORMS:-macos linux}
pythons=${PYTHONS:-3.12 3.13 3.14 3.14t 3.15 3.15t}
jobs=${JOBS:-3}
rust_python=${RUST_PYTHON:-${pythons##* }}
mkdir -p "${WORK:=$HOME/.cache/chameleon-rs-matrix}"
work=$(cd "$WORK" && pwd)
logs=$work/logs
seed=$work/seed

case " $pythons " in *" $rust_python "*) ;; *) echo "test_matrix: RUST_PYTHON=$rust_python is not in PYTHONS" >&2; exit 2 ;; esac
[ -n "${platforms// /}" ] || { echo "test_matrix: PLATFORMS is empty" >&2; exit 2; }

# Runs share the seed and the logs, so one at a time.
mkdir "$work/lock" 2> /dev/null || { echo "test_matrix: another run is using $work (if not, remove $work/lock)" >&2; exit 2; }
trap 'rmdir "$work/lock"' EXIT

mkdir -p "$logs"
rm -f "$logs"/*.log "$logs"/*.result

# One clone with the reference checkouts in temp/, copied for each cell.
if [ ! -d "$seed/.git" ]; then git clone -q "$repo" "$seed"; fi
git -C "$seed" fetch -q "$repo" "$sha"
git -C "$seed" checkout -qf --detach "$sha"
git -C "$seed" clean -qfdx -e /temp
for original in "$seed"/temp/*/.git; do
    if [ -d "$original" ]; then git -C "${original%/.git}" checkout -qf HEAD; fi
done
make -s -C "$seed" originals PY=python3 > "$logs/setup.log" 2>&1
make -s -C "$seed" temp/robyn-typing PY="uv run --no-project python" >> "$logs/setup.log" 2>&1
echo "test_matrix: $(git -C "$seed" log --oneline -1), $jobs cells at a time, load $(uptime | sed 's/.*averages*: //')"

# What a cell runs, in its own copy of the clone. $1: the commit. $2: the interpreter. $3: "rust" to run
# the Rust tests too, $4: the version, for uv.
#
# `cargo test` links libpython, which manylinux's Pythons come without, so on Linux the Rust tests
# use uv's build of the same version (PYTHONHOME: it doesn't know where it was installed).
cat > "$work/cell.sh" << 'EOF'
set -euo pipefail
export CARGO_BUILD_JOBS=4
test "$(git rev-parse HEAD)" = "$1"
changed=$(git status --porcelain)
if [ -n "$changed" ]; then echo "test_matrix: this copy is not $1: $changed"; exit 1; fi
rm -rf venv
uv venv -q venv --python "$2"
make dev DEV_GROUPS="--group dev"
if [ "${3:-}" = rust ]; then
    if [ "$(uname)" = Linux ]; then
        uv python install -q "$4"
        python=$(uv python find --no-project --managed-python "$4")
        home=$("$python" -c 'import sys; print(sys.base_prefix)')
        env PYO3_PYTHON="$python" PYTHONHOME="$home" LD_LIBRARY_PATH="$home/lib" make test-rust
    else
        make test-rust
    fi
fi
make test-python test-upstream test-upstream-rust
if [ "$4" = 3.14 ]; then make test-integration; fi
EOF

image() { case $1 in linux-x86_64) echo quay.io/pypa/manylinux_2_28_x86_64 ;; *) echo "quay.io/pypa/manylinux_2_28_$(uname -m | sed s/arm64/aarch64/)" ;; esac; }
platform() { case $1 in linux-x86_64) echo linux/amd64 ;; *) echo "linux/$(uname -m | sed s/x86_64/amd64/)" ;; esac; }

# The Rust toolchain, installed once before the cells share it: two installing it at a time break
# each other. The containers keep theirs in volumes.
for p in $platforms; do
    case $p in
    macos) (cd "$seed" && rustup toolchain install) >> "$logs/setup.log" 2>&1 ;;
    linux*)
        docker run --rm --platform "$(platform "$p")" -v "cr-matrix-$p-cargo:/root/.cargo" -v "cr-matrix-$p-rustup:/root/.rustup" \
            -v "$seed/rust-toolchain.toml:/w/rust-toolchain.toml:ro" -w /w "$(image "$p")" bash -c '
                test -x /root/.cargo/bin/rustup ||
                    curl -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal --default-toolchain none
                /root/.cargo/bin/rustup toolchain install' >> "$logs/setup.log" 2>&1 ;;
    esac
done

cell() {
    local p=$1 python=$2 rust=
    local name=$p-$python
    if [ "$python" = "$rust_python" ]; then rust=rust; fi
    local start=$SECONDS status=0
    if [ "$p" = macos ]; then
        (mkdir -p "$work/cells/$name" &&
            rsync -a --delete --exclude /target --exclude /venv "$seed/" "$work/cells/$name/" &&
            cd "$work/cells/$name" && bash "$work/cell.sh" "$sha" "$python" "$rust" "$python") > "$logs/$name.log" 2>&1 || status=$?
    else
        local abi
        abi=$(echo "$python" | sed -E 's/^3\.([0-9]+)(t?)$/cp3\1-cp3\1\2/')
        # Rosetta kills a process that asks for more memory than there are addresses (a Roman numeral
        # for 10**20, in Chameleon too), where Linux makes it a `MemoryError`.
        local skip=()
        if [ "$p" = linux-x86_64 ] && [ "$(uname -m)" = arm64 ]; then
            local test='tests/python/test_repeat.py::test_repeat_items_made_by_hand'
            skip=(-e "PYTEST_ADDOPTS=--deselect $test[big-list] --deselect $test[big-tuple] --deselect $test[big-generator] --deselect $test[big-empty]")
        fi
        docker run --rm ${skip[@]+"${skip[@]}"} --platform "$(platform "$p")" -v "cr-matrix-$p-cargo:/root/.cargo" -v "cr-matrix-$p-rustup:/root/.rustup" \
            -v "$seed:/seed:ro" -v "$work/cell.sh:/cell.sh:ro" "$(image "$p")" bash -c "
                export PATH=/root/.cargo/bin:\$PATH
                git config --global --add safe.directory '*'
                cp -a /seed /work && cd /work && bash /cell.sh $sha /opt/python/$abi/bin/python '$rust' $python" > "$logs/$name.log" 2>&1 || status=$?
    fi
    local counts
    counts=$(sed 's/\x1b\[[0-9;]*m//g' "$logs/$name.log" | grep -aoE '[0-9]+ (passed|failed)[^=]*in [0-9.]+s' | sed 's/ in .*//' | paste -sd '|' - || true)
    if [ $status -eq 0 ]; then echo PASS > "$logs/$name.result"; else echo FAIL > "$logs/$name.result"; fi
    echo "$(cat "$logs/$name.result")  $name  $((SECONDS - start)) s  $counts"
}
export -f cell image platform
export work logs seed sha rust_python

cells=0
for p in $platforms; do for python in $pythons; do cells=$((cells + 1)); done; done
for python in $pythons; do for p in $platforms; do echo "$p $python"; done; done |
    xargs -P "$jobs" -L 1 bash -c 'cell "$@"' _

passed=$(cat "$logs"/*.result 2> /dev/null | grep -c PASS || true)
sed 's/\x1b\[[0-9;]*m//g' "$logs"/*.log | grep -aE '^(FAILED|ERROR) ' | sort | uniq -c || true
echo "test_matrix: $passed of $cells cells passed at $sha"
[ "$passed" -eq "$cells" ]
