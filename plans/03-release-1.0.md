# Plan 03: 1.0

Status: in progress on the `feature/1.0` branch since 2026-12-22 (see the Log). The release is **1.0.62** (the build number carries on from
0.4.61). If anything ships in between, it goes up by one.

1.0 adds no big feature. It says the engine is finished, says what 1.x won't change, and tests both
claims. It also ships the unquoted-attribute security fix (`c15cebe`), which is on `main` but not on
PyPI.

## Where things stand (2026-12-22, at `c15cebe`)

| Check | Result |
|---|---|
| Open issues and pull requests | none |
| `make test` (macOS, Python 3.15) | passes: 4,295 of ours, and 238 of 238 upstream |
| `make test-integration` | passes |
| `make lint` | **fails**: three `serde_json` advisories. Criterion pulls it in for benchmarks; it isn't in the wheel |
| GitHub CI | **red**, and not for billing reasons any more: it found the bugs in phase 1 |
| Chameleon's newest suite (`40f8403`) | 4 tests fail, from two fixes merged after our pin |

`make test` covers one Python on one platform. That is how phase 1's bugs stayed hidden locally.

## Decided by Michael (2026-12-22)

1. **GitHub Actions is for releases only**, as in diskcache-oxide. `ci.yml` goes in phase 4. The Linux
   and six-Python coverage it gave moves to a script run on the mini (phase 1, step 5), because that is
   what found phase 1's bugs.
2. **The same 25 files as 0.4.61**: six Pythons on macOS arm64, Linux x86_64 and aarch64, and Windows
   x64, plus the sdist. musllinux, Intel macOS and Windows arm64 can come in a later 1.x.
3. **An 8-hour soak**, overnight.
4. **The work happens on `feature/1.0` and ends in a pull request.** After each phase, reviewers who
   haven't seen the work (the Rust architect and others) read it; then commit and push.
5. Phases 1 to 5 may run without stopping, and I may create the GitHub settings in phase 4, step 6.

## Phase 1: fix what CI found

All from CI run 49842668530. Reproduce each one before changing anything: Linux in Docker on the mini,
3.12 and 3.13 in venvs of their own.

1. **Litestar pages get the wrong content type on Linux.** Where the system's MIME table knows `.pt`,
   it says `application/vnd.snesdev-page-table`, and `chameleon_rs.litestar` trusts it, so a browser
   may download the page instead of showing it. macOS has no such entry. Fix: template suffixes such as
   `.pt` are HTML whatever the system says. `.xml` and `.txt` keep their guessed types, and an explicit
   `media_type` still wins. Test with a planted MIME entry, so it fails on every platform. Check the
   other integrations for the same lookup.
2. **A very deep expression kills the process on Python 3.12 and 3.13.** On a 256 KiB thread, on macOS
   and Linux, it ends in SIGBUS or SIGSEGV where 3.14 and later raise `RecursionError`. Find out whether
   the overflow is in our code or in CPython's own parser. Either way the result should be
   `RecursionError`. Templates are trusted, so this is a robustness bug, not a security hole.
3. **Ordinary templates don't compile on a 128 KiB thread on Linux** (`RecursionError`). Chameleon
   compiles them there. Measure what is left of the stack at entry, then tune the reserve or correct
   the claim.
4. **Two memory tests go over their limits on Linux** (217 to 242 MB against 200 MB, and 344 MB on
   3.14t). Work out whether that is the interpreter's own footprint or our growth. If it's the
   footprint, measure growth instead of raising the limit.
5. **A test matrix to replace CI**: one command that runs our suite and Chameleon's on all six Pythons,
   on macOS and in a Linux container, on the mini. It starts from a clean clone of a named commit, and
   fails if any cell fails or doesn't run.

Done when every cell of that matrix passes.

## Phase 2: latest Rust and crates

1. **Rust 1.99.0 to 1.100.1** in `rust-toolchain.toml`, with any new clippy lints fixed. The minimum
   supported Rust stays 1.90 unless a crate forces it up.
2. **`cargo update`**: 47 compatible bumps. `serde_json` 1.0.157 clears the advisories.
3. **fancy-regex 0.19 to 0.22** (tests only).
4. **comrak 0.57 to 1.4**, in a commit of its own because it writes our Markdown HTML.
   - Why: 1.2 and 1.3 fix slow-input (quadratic) bugs older than 1.0, in autolinks, strikethrough and
     link references, all on in our default profile. Untrusted Markdown can reach them.
   - Expect small output changes: footnotes, task-list markers, escaped pipes in tables, lists nested
     more than about 50 deep, and `math` code blocks.
   - Render the spec examples and the Markdown benchmark's document with both versions, read every
     difference, and list the ones users could see in the changelog.
   - comrak fixed the slow table cells we worked around in `table_cell`: remove ours if its version
     passes our timing test. Keep our table-cell budget, which is stricter than comrak's.
   - Add timing tests for the newly fixed cases.
5. **Python build tools**: maturin 1.15.0 to 1.17.0 in the hash-pinned release requirements. It came out
   today; if the phase 4 rehearsal has trouble with it, use 1.16.0, which built diskcache-oxide 1.0.12.

Done when `make lint test test-integration` passes and phase 6's benchmarks show no regression.

## Phase 3: catch up with Chameleon

Move the pin from `71e32cc` to `40f8403`: the vendored tests, the Makefile and the docs that name the
commit.

- **[#470](https://github.com/malthe/chameleon/pull/470)**: `tal:on-error` with a static attribute and
  a `tal:attributes` dictionary fails to compile, in both engines. Now it renders the fallback with the
  static attributes.
- **[#465](https://github.com/malthe/chameleon/pull/465)** (Michael's): names inside a function in a
  `<?python ?>` block stop leaking into the rest of the template. We already have the other half of that
  change.

Then update the counts and the "Ahead of Chameleon 4.6.1" table. Chameleon's new
[#472](https://github.com/malthe/chameleon/issues/472) (a cache path built from a file name) doesn't
affect rendering here, since we write no cache; `BaseTemplate.digest` has the same code, so copy the fix
if upstream makes one.

Done when Chameleon's suite passes in full at `40f8403`.

## Phase 4: publish from GitHub

The same design as diskcache-oxide's `plans/39-release-builds-on-github.md`, which has shipped 1.0.12:
**pushing to `release` builds, pushing a `v*` tag publishes those same files.** No PyPI token is stored
anywhere. This phase doesn't depend on 1 to 3.

1. **`release-build.yml`**, on a push to `release`: check that the commit is on `main` and the changelog
   has the version; build the sdist and 24 profile-guided wheels with the scripts we already have
   (`pgo_wheel.py`, `linux_wheel.sh`); run `check_wheel.py` on each; collect exactly the 25 expected
   files and write `SHA256SUMS`.
2. **`release-publish.yml`**: finds that build and checks it, then uploads. A `v*` tag goes to PyPI; a
   manual run on `release` goes to TestPyPI. Only the upload jobs can get a publishing token, and they
   run none of our code.
3. **Port** `release_files.py` and `release_find_build.sh`, with our names and file list.
4. **Delete `release.yml` and `ci.yml`**, so only one workflow can publish and nothing runs on a push to
   `main` or a pull request. `make release-local` and
   `make wheels-windows` stay as the fallback.
5. **A profile-guided build that falls back to a plain one fails the release.** Today it only warns. The
   Windows test suites, which only report today, also become blocking.
6. **GitHub settings**, made with `gh api`: environments `pypi` (only
   `v*` tags) and `testpypi` (only `release`), and rulesets so only admins can push `release` or `v*`
   tags.
7. **Michael, in the browser**, since PyPI has no API for this:

   | Site | Kind | Repository | Workflow | Environment |
   |---|---|---|---|---|
   | pypi.org | publisher on the project | `mikeckennedy/chameleon-rs` | `release-publish.yml` | `pypi` |
   | test.pypi.org | *pending* publisher (no project there yet) | `mikeckennedy/chameleon-rs` | `release-publish.yml` | `testpypi` |

8. **Rehearse** on TestPyPI with the merged 1.0 commit (a release builds only from `main`), then install from there on macOS, Linux and
   Windows. TestPyPI takes each file name once, so a second upload rehearsal would need a new version.

Done when the TestPyPI files match the build's checksums and pass `check_wheel.py`.

## Phase 5: say what 1.0 promises

1. **A "What 1.x promises" page** in the user guide, linked from the README. Proposed:
   - Code that runs on 1.0 runs on 1.x: no public name, argument, default or exception type is removed
     or changes meaning. Public means what the docs describe and each module exports.
   - Output stays Chameleon's, byte for byte, apart from the listed differences. When Chameleon fixes a
     bug, a 1.x MINOR release may follow it, with a changelog entry. Security fixes may change output.
   - **Not promised:** `offload=True` (still experimental), error message wording, speed figures,
     `template.source`, `_native`, exact Markdown HTML in edge cases, and which Pythons are supported.
2. **Read the public API once more before it freezes**: every `__all__`, signature and default, across
   the integrations. This is the last cheap moment to rename something.
3. **Metadata**: `Development Status :: 5 - Production/Stable`. Free threading moves from Beta to Stable
   only if phase 6's race runs are clean.
4. **Check the claims against today's code.** The compatibility page says every check runs on every
   change, but Zope 6.3's suite isn't in `make test-integration`: run it for 1.0 and correct the wording.
   The real sites were compared before unquoted attributes began to be quoted: run `realsite.py` again
   and update "byte-identical" if a page changed.
5. **Changelog, architecture notes, CLAUDE.md, `SECURITY.md`** (how to report a vulnerability), and turn
   on GitHub's private reporting, which is off.

Deliberately not in 1.0: the `chameleon_rs.zope` module, the Kitewing adapter (its branch stays as it
is), and reporting the remaining Chameleon bugs upstream.

## Phase 6: the gate, on the mini

The mini (M4 Pro, 14 cores, 24 GB) has Docker, `wrk`, Rust 1.100.1 and all six Pythons, but no checkout
of this repo yet. It has other services on it, so record the load around each run, and run one heavy
job at a time. Test the GitHub-built wheels from phase 4 where possible: those are what ships.

| Lane | What runs | Passes when |
|---|---|---|
| **Correctness** | Our suite, Chameleon's and the integrations, on six Pythons, macOS and Linux arm64 | all green |
| **Speed** | 0.4.61 from PyPI against 1.0: listing, macros, app page, partials, compile, Markdown, async. Alternating rounds, medians, on 3.14 and 3.14t | no row more than 5% slower |
| **GitHub wheels** | GitHub's macOS wheel against a local build of the same commit | no row more than 10% slower |
| **Load** | An app-shaped site on Granian, single-threaded with asyncio as in production, under `wrk`; sync and async views; 1.0 against 0.4.61, with stock Chameleon for reference | no errors, throughput and p99 within 5% of 0.4.61 |
| **Races** | 3.14t and 3.15t: many threads sharing templates, with reloads, `configure()`, the Markdown cache, errors and `offload=True` going on. Then the thread tests under ThreadSanitizer, with a free-threaded CPython built for it (reuse oxide's lane D container) | right output every time, no crash, no unexplained race |
| **Memory** | The same mix plus cancelled async renders and constantly new templates; then AddressSanitizer with leak checking on Linux | memory flat after warm-up, no leak in our code |
| **Soak** | The memory mix for 8 hours, on 3.14 and 3.14t | no error, no crash, no upward drift |

New code: a load app and a soak script under `bench/`. We have neither today. Miri is left out: our own
code forbids `unsafe`, so the sanitizers on the whole extension tell us more.

x86_64 Linux gets correctness from the release build, which tests each wheel on a native runner, and not
speed: the mini would only emulate it. Windows gets
`check_wheel.py` on GitHub, plus Michael's install from TestPyPI.

A fix found here goes back through the lanes it could affect. A change to the renderer means a new soak.

## Phase 7: release

1. The Rust architect reviews everything since 0.4.61. Fix what it finds and re-run the affected lanes.
2. Version 1.0.62 and a dated changelog entry. `make lint test test-integration` and the test matrix
   pass, the pull request is merged, and `main` has the commit.
3. Push that commit to `release` and wait for the 25 files.
4. **Michael tags it**, or tells me to: `git tag -a v1.0.62 <commit>`, then push that tag by name. This
   publishes to PyPI and can't be undone, so it is the go decision.
5. Compare PyPI's checksums with the build's and install on a clean machine.
6. `gh release create` with the changelog entry and the published files, then rebuild the docs site,
   which takes its version from that release.
7. Michael revokes the old PyPI upload token.

If the upload stops partway, use "Re-run failed jobs", never "Re-run all jobs". If the release is bad,
yank it and ship 1.0.63.

## Order

Phases 1 to 3 run in order, since each needs a clean baseline. Phase 4 can go alongside them; its
TestPyPI rehearsal needs the version bump on `main`, so it waits for the pull request. Phase 6 needs
everything before it, though its scripts can be written early. Each phase ends with fresh reviews, a
commit and a push to `feature/1.0`. Git pushes use `gh`'s credentials.

If 1.0 slips, ship the security fix by itself as 0.5.62 rather than hold it.

## Log

- 2026-12-22: drafted.
- 2026-12-22: Michael's answers folded in, and the work started on `feature/1.0`.
- 2026-12-22: phase 1. Causes: Debian's MIME table; CPython 3.12/3.13's unchecked C recursion in the
  parser, the compiler and (3.13) freeing trees; a claim about 128 KiB threads that is only true on
  macOS (Chameleon needs 144 KiB on Linux too); and Linux's `ru_maxrss`, which a child process inherits
  from pytest. The first two were bugs in the package, the others in the tests.
  The matrix found one more on its first run: constants were never folded on 3.12 and 3.13.
  Two reviews: the Rust architect crashed the first version of the stack fix three more ways (a chained
  error holding the tree, `yields` recursing, a warnings hook that switches greenlets: the first two
  fixed, the third documented), and a second reviewer found ways the matrix could pass without testing.
  12 of 12 cells passed, `linux-3.15t` on a second run: its first stopped in the matrix's own setup
  (manylinux's Pythons have no libpython for `cargo test` to link).
- 2026-12-22: phase 2. Rust 1.100.1, 47 crate updates, fancy-regex 0.22, maturin 1.17: no change in
  output. comrak 1.4 changes Markdown output in edge cases (changelog). Two reviews: the Rust architect
  found output changes the comparison had missed (CRLF text above all), and a security tester found no
  escapes, but a table budget that let 2.5 KB of text make 2.5 MB of HTML; fixed.
- 2026-12-22: phase 3. Chameleon's suite passes at `40f8403`, 249 of 249. #465 needed more than the
  "other half" above: a function's parameters and inner names still outlived it, and a fill shared the
  page's namespace, at compile time and at run time. Two reviews (the Rust architect, and a tester who
  rendered 212,000 generated templates on both engines) then found a fill run by a stock Chameleon macro
  still sharing it, a builtin's name declared `global` and bound by a `def` losing its mark, and three
  places where Chameleon had moved and we hadn't (`match` captures, `except ... as` over a parameter).
  All fixed; older differences they found are on the compatibility page.
- 2026-12-22: phase 4. The workflows, `release_files.py` and `release_find_build.sh` are ported,
  `ci.yml` and `release.yml` are gone, and `make release-check` runs what `ci.yml` did (`docs/releasing.md`
  has the steps). A temporary branch ran the whole build on GitHub: 25 files, all profile-guided and tested,
  Windows included. Two reviews (the Rust architect on the build, a supply-chain reviewer on publishing)
  found no way to publish a wrong build, but packages from PyPI that ran beside a wheel before it was saved
  (now after), a partial upload that "Re-run all jobs" made impossible to finish (the index's checksums are
  now compared with the build's), builds that didn't insist on `Cargo.lock`, and wrong recovery advice.
  This differs from diskcache-oxide in those places. Still open: the publishers on pypi.org and
  test.pypi.org, which only Michael can add, and the TestPyPI rehearsal, which needs the merge to `main`.
- 2026-12-22: phase 5. `user_guide/stability.qmd` is the promise, `test_public_api.py` holds us to it
  (227 names), and `SECURITY.md` is there with GitHub's private reporting on. Zope 6.3's suite passes on
  1.0 (1,736 tests). The real sites could not be crawled again: their October adapters no longer exist.
  Instead, a scan of their 239 templates found none using a construct whose output changed, and both
  engines render them alike (238 identical, 1 raising the same error). `response(mimetype=...)` stays a
  template variable (architecture.md). Two reviews: the Rust architect found that a `configure()` without
  a folder moved an app set up with two folders, a race between `configure()` and `clear()` on
  free-threaded builds, and that the freeze test missed all ten breaking changes it tried; a fresh reader
  ran every example in the guide and found a README claim, a security policy and a promise page that said
  more than is true. All fixed. Left for 1.x: `ErrorPage` can't be unpickled, `install()` followed by
  `install(integrations=False)` keeps the aliases already made, and Robyn can send a charset twice. Phase 6
  runs the fuzzers at 20,000 examples, which the compatibility page claims.
- 2026-12-22: phase 6, all lanes but the soak, on `705e6cf` and GitHub's wheels of it. 12 of 12 cells, emulated
  x86_64 Linux and our suite on the macOS wheels: green (no chameleon-robyn on Linux arm64: Robyn has no
  wheel there). Speed against 0.4.61: worst row +4.1% on 3.14 (Markdown), +1.5% on 3.14t. GitHub's wheel
  against a local build: worst +2.2%. Load: throughput within 1.0%, p99 at most +2.9%, no errors. Races on
  3.14t and 3.15t: 23 million checked operations, none wrong. ThreadSanitizer and AddressSanitizer: no
  reports. Fuzzers at 20,000 examples: no new differences.
  The gate found bugs, fixed in `3b20da0` and `705e6cf`: with `auto_reload`, a render on another thread
  could get the old version of a changed file; pyramid_chameleon's `page.pt#macro` could render the whole
  page on the first simultaneous requests; the first partials on several threads could raise a `TypeError`
  on free-threaded builds; four narrower races; and shadow mode compared with old source after `write()`.
  Two reviews: a fresh reader planted seven faults that the first soak script missed, so it was rewritten,
  and the Rust architect found more of the races. The first 8-hour soak was stopped after two minutes for
  a false alarm: the script mangled its own expected text when a random id contained its sample id.
- 2026-12-22: before the release, the code was gone over for people to read (Michael's request; tag
  `pre-humanize` is local). In order: comments and docstrings, code nothing used, duplicated code and
  long modules, the core crate's long files, the long test files, the extension crate's long files, and
  the leading underscores of internal names. Each part had its own fresh review, and none found a change
  in behaviour beyond the fixes below. What they did find, all fixed: the soak script excused more
  errors around `clear()` than it should and served web pages from one thread only, the `match` code
  had lost its license notice, a test of interrupted renders proved nothing, and two tests needed
  packages they didn't ask for, and the stability page had stopped excluding Chameleon's own underscore
  names from the promise.
  Reading the code closely found bugs too, each now with a test: an async render dropped while waiting
  could stay in memory for good, a `tal:case` in a fill with its `tal:switch` outside raised our
  internal error, a `default_marker` of `None` was ignored, and an unpacking message lacked its count.
  Speed against `164932e`, before any code moved, one release build each: the same or up to 1.6% faster.
  Because the shipping code changed, phase 6 runs again on it, soak included.
- 2026-12-22: phase 7's review, done early, since a fix costs a new soak. Two reviews of everything since
  0.4.61. The Rust architect found the rest sound, and one gap: a no-break space after an unquoted attribute's
  `=` got around the new quotes. The other upgraded from 0.4.61 and tried every changelog entry on both, and
  found the serious one: those quotes broke tags inside a script's strings (`"<a href=${x}>"`) and let a value
  run as code there, which 0.4.61 didn't. Inside `<script>` and `<style>` the value is unquoted again, with
  both quotes escaped. A review of that fix caught that it also exempted `<metal:style>` and `<x:script>`,
  whose content is markup. Known and documented: a slot or macro written outside a script still gets quotes
  when its output lands in one. Left alone: a no-break space between attributes, which a browser misreads
  for quoted attributes too. None of 287 real templates (two sites and Zope) has the construct.
  Also from these reviews: the licences of the crates in the wheel (`make notices`), a few changelog and release
  guide corrections, and `main` merged in. `copy.deepcopy()` of a file template fails, as in 0.4.61: for 1.x.
  The first try of the final soak had stopped on a CPython bug, not ours (reported on python/cpython#130272);
  the next was stopped after 1.6 clean hours for this fix. Phase 6 runs once more, on `1d8cbb1`.
- 2026-12-22: phase 6 on `1d8cbb1` and GitHub's wheels of it, all but the final soak and the timed lanes. 12 of 12
  cells. Our suite on the macOS wheels of all six Pythons. Races on 3.14t and 3.15t: 16 million checked
  operations, none wrong. ThreadSanitizer and AddressSanitizer: no reports. Emulated x86_64 Linux: green but for
  one test, which asks for a string of 10**17 characters: Python raises `MemoryError` on a real machine, and the
  emulator kills the process, with plain Python and with stock Chameleon too.
  The soaks of `705e6cf` ran their 8 hours: 1.8 billion operations, no errors, memory flat at 29 and 60 MiB. The
  script failed them for slowing to 60%, but the rate was flat for five hours and dropped in the minute this
  gate's other runs started beside them.
- 2026-12-23: phase 6 done, on `1d8cbb1`. The final soak ran its 8 hours on 3.14 and 3.14t side by side, with web
  pages served from Flask, Litestar and Starlette: 213 million and 1.99 billion operations, no failures, memory
  flat (62 and 117 MiB at the end) and the rate level from the first hour, when the other lanes stopped, to the
  last. Speed against 0.4.61: no row more than 5% slower. The worst are attributes (+4.1% on 3.14, +0.9% on 3.14t)
  and Markdown (+3.6% and +3.9%); long text is 5% to 9% faster. Load on Granian: requests within 0.8%, p99 at
  most +0.4%, no errors, the same peak memory. So the free-threading classifier moves from Beta to Stable.
- 2026-12-23: phase 7, the version: 1.0.62 with its changelog entry. Every part of `make release-check` passes on it,
  a profile-guided build included. Run again on it, since the renderer changed after their last run: the fuzzers at
  20,000 examples, with no new differences, and Zope 6.3's suite, 1,736 tests, no failures. What remains is the merge, the TestPyPI rehearsal and the tag, which is Michael's.
- 2026-12-23: **1.0.62 is released.** #29 merged as `19d5204`, which was built, rehearsed on TestPyPI, tagged and
  published through trusted publishing. One of the 24 wheel jobs needed a re-run: its test could not download
  pydantic-core. PyPI has all 25 files, equal to the build's, and they install on macOS and Linux arm64. Our suite
  passes on the macOS wheels of all six Pythons. The GitHub release is out and `site/` is rebuilt. `strict_names`
  stays off by default for all of 1.x (Michael's decision). Five small bugs are left for 1.x: #30 to #34. Left to
  Michael: update the live docs site, and revoke the old PyPI upload token.
