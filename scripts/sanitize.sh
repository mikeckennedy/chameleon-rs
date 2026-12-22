#!/usr/bin/env bash
# The extension under ThreadSanitizer and AddressSanitizer, before a release that changes the
# engine. Linux, in Docker; on the Mac mini.
#
#   scripts/sanitize.sh thread|address [MINUTES]     # MINUTES of bench/soak.py after the tests; default 2
#
# thread:  a free-threaded CPython 3.14 built with ThreadSanitizer, the extension and Rust's standard
#          library too; the thread, async, Markdown and partials tests, then the soak on 8 threads.
# address: the stock CPython 3.14 with its allocations given to malloc, the extension under
#          AddressSanitizer; the whole Python suite, then the soak with leaks checked at exit.
#
# Both first prove that they can report: a race and an overflow made on purpose. Passes when the tests
# and the soak do and no report has our extension in its stacks; the other reports are counted.
# The image and the ThreadSanitizer CPython are diskcache-oxide's (its docker/linux-dev.Dockerfile and
# scripts/sanitize.sh, lane D, which builds that Python into the volume). It tests the files of this
# checkout, committed or not, and needs temp/chameleon and temp/chameleon_partials (`make originals`).
# Logs: OUT, default ~/.cache/chameleon-rs-sanitize/<lane>.
set -euo pipefail

if [ "${1:-}" != inside ]; then
    lane=${1:?thread or address}
    case $lane in thread | address) ;; *) echo "sanitize: thread or address, not $lane" >&2; exit 2 ;; esac
    repo=$(cd "$(dirname "$0")/.." && pwd)
    out=${OUT:-$HOME/.cache/chameleon-rs-sanitize/$lane}
    mkdir -p "$out"
    rm -f "$out"/*.log "$out"/report.*
    # SYS_PTRACE: LeakSanitizer stops the process's threads to look for pointers.
    exec docker run --rm --cap-add SYS_PTRACE --name "chameleon-rs-san-$lane" -v "$repo:/src:ro" -v "$out:/out" \
        -v "cr-san-$lane:/cache/target" -v "${CPYTHON_VOLUME:-dco-cpython-san}:/cache/cpython-san:ro" \
        "${IMAGE:-dco-linux-dev}" bash /src/scripts/sanitize.sh inside "$lane" "${2:-2}"
fi

lane=$2 minutes=$3
work=$HOME/work
mkdir -p "$work"
tar -C /src --exclude ./.git --exclude ./target --exclude ./venv --exclude ./dist --exclude ./site --exclude './temp/venv*' \
    --exclude '*.so' -cf - . | tar -C "$work" -xf -
cd "$work"
RUSTUP_TOOLCHAIN=$(rustup toolchain list | sed -n 's/^\(nightly[^ ]*\).*/\1/p' | head -1)
CARGO_BUILD_TARGET=$(rustc -vV | sed -n 's/^host: //p')
export RUSTUP_TOOLCHAIN CARGO_BUILD_TARGET CARGO_TARGET_DIR=/cache/target
export CARGO_PROFILE_RELEASE_STRIP=none CARGO_PROFILE_RELEASE_DEBUG=line-tables-only
export CARGO_PROFILE_RELEASE_LTO=false CARGO_PROFILE_RELEASE_CODEGEN_UNITS=16
symbolizer=$(command -v llvm-symbolizer || command -v llvm-symbolizer-23)

if [ "$lane" = thread ]; then
    prefix=$(ls -d /cache/cpython-san/*-tsan-ft | tail -1)
    python=$prefix/bin/python3.14t
    export CARGO_UNSTABLE_BUILD_STD=std,panic_unwind
    # The extension uses the interpreter's runtime. Without outline-atomics, every atomic is one it sees.
    export RUSTFLAGS="-Zsanitizer=thread -Zexternal-clangrt"
    case $CARGO_BUILD_TARGET in aarch64*) RUSTFLAGS+=" -Ctarget-feature=+lse,-outline-atomics" ;; esac
    options="halt_on_error=0 exitcode=0 color=never second_deadlock_stack=1 print_suppressions=1 allocator_may_return_null=1"
    options+=" history_size=4 external_symbolizer_path=$symbolizer suppressions=$prefix/suppressions_free_threading.txt"
    sanitized() { local log=$1; shift; env TSAN_OPTIONS="$options log_path=/out/report.$log" "$@"; }
    canary='
import ctypes, threading
b = ctypes.create_string_buffer(4096)
def hammer(v):
    for _ in range(20000): ctypes.memset(ctypes.addressof(b), v, 4096)
ts = [threading.Thread(target=hammer, args=(v,)) for v in (1, 2)]
[t.start() for t in ts]; [t.join() for t in ts]'
    symbol=__tsan_ expected='WARNING: ThreadSanitizer: data race'
    # Not pydantic: its extension isn't instrumented, so its synchronization would look like races.
    packages=(pytest hypothesis setuptools mistune)
    tests=(tests/python/test_threads.py tests/python/test_async.py tests/python/test_markdown.py tests/python/test_partials.py)
    threads=8
else
    python=$(uv python find --no-project 3.14)
    export RUSTFLAGS="-Zsanitizer=address"
    runtime=$(clang-23 -print-file-name="libclang_rt.asan-$(uname -m).so")
    options="halt_on_error=0 color=never allocator_may_return_null=1 detect_stack_use_after_return=1"
    # Leaks: in the soak only. The tests start and kill processes, and pytest keeps what failed.
    sanitized() {
        local log=$1 leaks=0
        shift
        if [ "$log" = soak ]; then leaks=1; fi
        env LD_PRELOAD="$runtime" PYTHONMALLOC=malloc ASAN_SYMBOLIZER_PATH="$symbolizer" LSAN_OPTIONS=exitcode=0:max_leaks=0 \
            ASAN_OPTIONS="$options detect_leaks=$leaks log_path=/out/report.$log" "$@"
    }
    canary='import ctypes; b = ctypes.create_string_buffer(64); ctypes.memset(ctypes.addressof(b) + 64, 0, 8)'
    symbol=__asan_ expected='heap-buffer-overflow'
    packages=(pytest hypothesis setuptools mistune pydantic "flask[async]" quart fastapi httpx litestar setproctitle)
    tests=(tests/python/test_*.py)
    # These measure how deep a template may nest on a given stack, and AddressSanitizer makes the
    # frames several times larger (4 KiB for one of the evaluator's). They run everywhere else.
    leave_out="not test_deep_nesting_is_a_recursion_error and not test_nesting_chameleon_compiles and not on_a_small"
    threads=4
fi

echo "sanitize: $lane, $("$python" -VV), $RUSTUP_TOOLCHAIN"
uv venv -q venv --python "$python"
uv pip install -q --python venv/bin/python "${packages[@]}" -e temp/chameleon -e temp/chameleon_partials
uv tool run -q maturin build --release --target "$CARGO_BUILD_TARGET" -i "$PWD/venv/bin/python" -o wheels > /out/build.log 2>&1 ||
    { tail -40 /out/build.log; exit 1; }
uv pip install -q --python venv/bin/python --no-deps wheels/*.whl
extension=$(find venv/ -path '*/chameleon_rs/_native*.so')
[ "$(nm -D --undefined-only "$extension" | grep -c "$symbol")" -gt 0 ] || { echo "sanitize: the extension isn't instrumented"; exit 1; }
sanitized canary venv/bin/python -c "$canary" > /out/canary.log 2>&1 || true
grep -q "$expected" /out/report.canary.* || { echo "sanitize: the canary wasn't reported"; exit 1; }
rm -f /out/report.canary.*

status=0
# A process per test file, five at a time.
one_file() { local name; name=$(basename "$1" .py); sanitized "$name" venv/bin/python -X faulthandler -m pytest -q --durations=3 -k "${leave_out:-test}" "$1" > "/out/$name.log" 2>&1; }
running=()
for file in "${tests[@]}"; do
    while [ "$(jobs -rp | wc -l)" -ge 5 ]; do sleep 0.2; done
    one_file "$file" & running+=("$!:$file")
done
for one in "${running[@]}"; do wait "${one%%:*}" || { status=1; echo "sanitize: ${one#*:} failed"; }; done
grep -hE '^(FAILED|ERROR) ' /out/test_*.log | cut -c1-300 | head -40 || true
grep -hoE '[0-9]+ (passed|failed|skipped|errors?)' /out/test_*.log | awk '{ n[$2] += $1 } END { for (k in n) printf "%d %s  ", n[k], k; print "" }'
sanitized soak venv/bin/python bench/soak.py --minutes "$minutes" --threads "$threads" --stall 300 --grow 1000 --out /out/soak \
    > /out/soak.log 2>&1 || status=1
tail -4 /out/soak.log

# One report per blank-line block (LeakSanitizer) or ==== block (the others).
venv/bin/python - << 'EOF' || status=1
import collections, glob, re, sys

text = '\n'.join(open(f, errors='replace').read() for f in glob.glob('/out/report.*'))
kind = re.compile(r'WARNING: ThreadSanitizer: ([^(\n]+)|ERROR: AddressSanitizer: (\S+)|^(Direct|Indirect) leak of ', re.M)
reports = [r for r in re.split(r'={18}|\n\n(?=Direct leak|Indirect leak)', text) if kind.search(r)]
ours = collections.Counter()
for report in reports:
    if 'chameleon' in report:
        frames = re.findall(r'^\s+#\d+ (?:0x\w+ in )?(.+?) (?:\(|/)', report, re.M)
        mine = [f for f in frames if 'chameleon' in f][:3] or frames[:3]
        ours[next(filter(None, kind.search(report).groups())).strip() + ': ' + ' < '.join(mine)] += 1
print(f'sanitize: {len(reports)} reports, {sum(ours.values())} with our extension in them')
for name, count in ours.most_common(40):
    print(f'{count:6} {name[:300]}')
sys.exit(1 if ours else 0)
EOF
echo "sanitize: $lane $([ $status = 0 ] && echo passed || echo FAILED)"
exit $status
