#!/usr/bin/env bash
# The extension under ThreadSanitizer and AddressSanitizer, before a release that changes the
# engine. Linux, in Docker; on the Mac mini.
#
#   scripts/sanitize.sh thread|address [MINUTES]     # MINUTES of bench/soak.py after the tests; default 2
#
# thread:  a free-threaded CPython 3.14 built with ThreadSanitizer, the extension and Rust's standard
#          library too; the thread, async, concurrency, Markdown and partials tests, then the soak on 8 threads.
# address: the stock CPython 3.14 with its allocations given to malloc, the extension under
#          AddressSanitizer; the whole Python suite, then the soak with leaks checked at exit.
#
# Both first prove that they can report: a race, an overflow and a leak of one of our strings, made on
# purpose. Passes when the tests and the soak do and there is no report, except leaks with none of our
# frames, which are counted.
# The image and the ThreadSanitizer CPython are diskcache-oxide's (its docker/linux-dev.Dockerfile and
# scripts/sanitize.sh, which builds that Python into the volume). It tests the files of this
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
    tests=(tests/python/test_threads.py tests/python/test_async.py tests/python/test_concurrent.py tests/python/test_markdown.py tests/python/test_partials.py)
    # A process each for the slowest.
    for test in test_generated_partials_render_async_like_chameleon_partials test_generated_templates_render_async_like_chameleon \
        test_awaitables_at_every_position_render_like_chameleon; do
        tests+=("tests/python/test_async.py::$test")
        leave_out="${leave_out:+$leave_out and }not $test"
    done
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
        if [ "$log" = soak ] || [ "$log" = canary-leak ]; then leaks=1; fi
        env LD_PRELOAD="$runtime" PYTHONMALLOC=malloc ASAN_SYMBOLIZER_PATH="$symbolizer" \
            ASAN_OPTIONS="$options detect_leaks=$leaks log_path=/out/report.$log" "$@"
    }
    canary='import ctypes; b = ctypes.create_string_buffer(64); ctypes.memset(ctypes.addressof(b) + 64, 0, 8)'
    symbol=__asan_ expected='heap-buffer-overflow'
    packages=(pytest hypothesis setuptools mistune pydantic "flask[async]" quart fastapi httpx litestar setproctitle)
    rm tests/python/test_robyn.py  # Robyn has no wheel for Linux arm64; this is the script's own copy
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
if [ "$lane" = address ]; then
    sanitized canary-leak venv/bin/python -c '
import ctypes, chameleon_rs
text = chameleon_rs.PageTemplate("<p>${x}</p>")(x="leak" * 100)
ctypes.pythonapi.Py_IncRef(ctypes.py_object(text))
del text' > /out/canary.log 2>&1 || true
    python3 /src/scripts/sanitize_reports.py /out/report.canary-leak.* > /out/canary-leak.log || true
    grep -q 'leak.*chameleon' /out/canary-leak.log ||
        { echo "sanitize: a leak made through our extension wasn't reported as ours"; cat /out/canary-leak.log; exit 1; }
fi
rm -f /out/report.canary*

status=0
# A process per test file, five at a time.
log_name() { basename "$1" .py | sed 's/.*:://'; }
one_file() {
    local name choice=test
    name=$(log_name "$1")
    case $1 in *::*) ;; *) choice=${leave_out:-test} ;; esac
    sanitized "$name" venv/bin/python -X faulthandler -m pytest -q --durations=3 -k "$choice" "$1" > "/out/$name.log" 2>&1
}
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
# Whatever the exit statuses say, every file of tests and the soak must have got to its end.
for file in "${tests[@]}"; do
    grep -qE '^[0-9]+ (passed|skipped)|^[0-9]+ deselected' "/out/$(log_name "$file").log" || { status=1; echo "sanitize: $file didn't finish"; }
done
grep -q '^passed$' /out/soak.log || status=1

python3 /src/scripts/sanitize_reports.py /out/report.* || status=1
echo "sanitize: $lane $([ $status = 0 ] && echo passed || echo FAILED)"
exit $status
