# Releasing

GitHub builds a release and publishes it; nothing is uploaded from a laptop and no PyPI token is stored
anywhere. **Pushing a commit to `release` builds the 25 files. Pushing a `v*` tag on that commit publishes
those same files to PyPI, and that can't be undone.** The design is `plans/03-release-1.0.md`, phase 4.

No workflow runs the tests on a push to `main` or on a pull request: steps 2 and 3 are where they run.

## Steps

1. **Version and changelog**, on a branch: `version` in `Cargo.toml` (and `cargo check`, for
   `Cargo.lock`), and `## [X.Y.N] - YYYY-MM-DD` in `CHANGELOG.md`. The last number goes up by one with every
   release and never resets.
2. **`make release-check`**: lint, all tests, the integration suites, the oldest supported Rust, the docs,
   and both suites on a profile-guided build. It also rewrites `THIRD-PARTY-NOTICES.txt` (with
   `cargo install cargo-about`) and stops if that changed: commit the new one.
3. **`make test-matrix`** on the Mac mini: both suites on six Pythons, on macOS and Linux arm64, and the
   integration suites on 3.14. Then `PLATFORMS=linux-x86_64 PYTHONS=3.14 make test-matrix`: the release build
   runs only Chameleon's suite on x86_64, not ours. (Emulated there, so slow; a timing test may fail.)
   The compatibility page also claims two checks no target runs: the fuzzers at 20,000 examples
   (`CHAMELEON_RS_FUZZ_EXAMPLES=20000 venv/bin/python -m pytest -q tests/python/test_*fuzz.py tests/python/test_parser.py`)
   and Zope's own suite (`plans/02-zope-integration.md`).
   After a change to the engine also run, on the mini: `scripts/sanitize.sh thread` and `address`,
   `bench/bench_wheels.py` and `bench/load.py` against the released version, and `bench/soak.py --web` overnight
   (with Flask, Starlette and Litestar installed beside the wheel).
4. **Merge to `main`**, then build that commit:

   ```sh
   git fetch origin && git push origin origin/main:refs/heads/release
   run=$(gh run list --workflow release-build.yml --branch release --commit "$(git rev-parse origin/release)" \
         --limit 1 --json databaseId --jq '.[0].databaseId')   # repeat until it finds one
   gh run watch "$run" --exit-status
   ```

   It refuses a commit that isn't on `main` or a version without a dated changelog entry. Every wheel is
   tested on the machine that built it: a smoke render, Chameleon's suite and the typing test.
   For our own suite on the wheels themselves: `gh run download "$run" -n release-files -D /tmp/wheels`, then
   `scripts/test_wheels.sh /tmp/wheels` on the mini. Steps 2 and 3 test other builds of the same code.
5. **Rehearse on TestPyPI** (optional, once per version, since an index never takes a file name twice):
   `gh workflow run release-publish.yml --ref release`.
6. **Publish**: tag the commit at the tip of `release`, and push that tag by name.

   ```sh
   git fetch origin
   git tag -a vX.Y.N -m "Release X.Y.N" origin/release
   git push origin vX.Y.N
   ```

7. **Check it, then make the GitHub release**, with the version's changelog section as its notes:

   ```sh
   uvx --refresh --from chameleon-rs==X.Y.N python -c "import chameleon_rs; print(chameleon_rs.__version__)"
   run=$(scripts/release_find_build.sh "$(git rev-parse 'vX.Y.N^{commit}')")
   gh run download "$run" -n release-sums -D /tmp/sums
   python3 scripts/release_files.py index /tmp/sums/SHA256SUMS X.Y.N   # good: "already has all 25 files" (and exit code 1: nothing to upload)
   gh release create vX.Y.N --title vX.Y.N --notes-file notes.md
   ```

8. **`make docs`**, and commit `site/`. This comes last because the site takes its version from the GitHub release.
   Until then, links on PyPI to pages new in this release don't work, so do it right away.

## When something fails

- **The build:** fix it on `main` and push it to `release` again, as in step 4. For a runner's hiccup, "Re-run failed
  jobs".
- **The tag was pushed before the build finished:** nothing was uploaded. When the build has succeeded, re-run the
  failed jobs of the publish run.
- **The tag is on the wrong commit, or misspelled:** it is refused, and nothing was uploaded. Delete it
  (`git push origin :vX.Y.N; git tag -d vX.Y.N`) and tag again.
- **The upload stopped partway:** re-run the failed jobs, or all of them. The files PyPI already has are compared
  with the build's, and only the missing ones are uploaded.
- **"Files that are not from this build":** the version was uploaded from another build and is spent. Release the
  next number.
- **The build's files have expired** (after 30 days; GitHub won't re-run such a build either, and pushing the same
  commit again starts nothing): put a new commit on `main`, such as the changelog's new date, and start at step 4.
- **Nothing starts after `git push --tags`:** push the one tag by name. GitHub starts nothing when more than three
  tags arrive at once.
- **GitHub is down:** `make release-local` builds the macOS and Linux wheels and the sdist from a clean clone,
  and `make wheels-windows` the Windows ones, on Windows. `uv publish` then needs a token from PyPI.

To see what a tag would publish, or to check downloaded files by hand:

```sh
scripts/release_find_build.sh "$(git rev-parse origin/release)"
python3 scripts/release_files.py --help
```

## Settings this relies on

| Where | What |
|---|---|
| GitHub environments | `pypi` deploys only from `v*` tags, `testpypi` only from the `release` branch |
| GitHub rulesets | only admins can create, move or delete `release` and `v*` tags |
| pypi.org, the project's publishing page | trusted publisher `mikeckennedy/chameleon-rs`, workflow `release-publish.yml`, environment `pypi` |
| test.pypi.org | the same, with environment `testpypi` (a *pending* publisher until the first upload) |
