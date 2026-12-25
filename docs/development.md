# Development notes

Notes for working on WinLauncher itself: its command line, how fast searches
are and how releases are built. The README covers building and testing.

## Command line

```powershell
python -m winlauncher                         # start in the tray
python -m winlauncher --show                  # start and open the search bar
python -m winlauncher --settings Plugins      # open Settings at a page, such as Telegram
python -m winlauncher --restart               # restart the running instance
python -m winlauncher --no-hooks              # no global shortcuts or Explorer typing
python -m winlauncher --data-dir D:\Temp\Try  # separate settings and catalog
python -m winlauncher --version
```

WinLauncher starts quietly in the tray; press <kbd>Ctrl</kbd> <kbd>Ctrl</kbd> to search.
Starting it again opens the running instance's search bar, unless the second start
uses `--background`. With `--settings PAGE` it opens the running instance's Settings
at that page (a page's or a plugin's name, in any case); `--restart` restarts the
running instance, or starts one if none runs. `--replace` is Restart's own: it only
waits for the running instance to quit, so typed by hand it waits in vain.

## Local checks and disk space

Run the following commands from the repository root. Each mode checks Ruff
and verifies the prebuilt Windows loader against its sources and binary digest.

| Command | Test scope | Local Rust compilation |
| --- | --- | --- |
| `python tools/check.py --quick` | Core search, catalog repairs, calculator, settings transfer, plugin ranking and releases | None |
| `python tools/check.py -k test_explorer_flow` | Matching unittest names. Repeat `-k` for more patterns. | None |
| `python tools/check.py` | One complete suite in automatic engine mode | Only crates whose last successful check is missing or stale |
| `python tools/check.py --full` | Complete suite with Python, then with the installed native extension | Always checks both crates |

Use the quick or targeted mode while editing, the default before committing
and the full mode for releases or after changing the Rust toolchain.
Python 3.12 and newer report the five slowest tests per pass. The full suite
includes Git repositories, process startup, Windows integration and Qt flows.
The installed Python extension is loaded directly. Cargo tests compile a
separate test binary and do not install a new extension. After changing Rust
search code, build and install a matching wheel to exercise it from Python.
CI always builds the wheel for the current commit.

Each crate has one 64-byte SHA-256 record under `.runtime/`. It covers the
crate sources, tests, build scripts, resources, manifest and lockfile. A
failed check invalidates the record. The records do not track compiler,
environment or system library changes. Debug builds omit debug symbols and
incremental state. The checker removes both crates' debug builds in a
`finally` block, including after failure. After standalone Rust checks, use
`cargo clean --manifest-path native/Cargo.toml --profile dev` and the same
command with `loader/Cargo.toml`. Release builds, installed extensions,
backup markers and the shared Cargo registry stay in place.

## Windows loader

The small Rust host has its own version. Do not bump it for ordinary application
releases. Its prebuilt Windows x64 template is committed in
`winlauncher/platform/bin`, like pip's launcher stubs, and ships in wheels and
source distributions. It works without the optional Rust search engine.

Tests that start a real WinLauncher set `WINLAUNCHER_OFFLINE=1` for it: such an
instance contacts nothing on its own (internet check, update check, plugin source
check), so a firewall is not asked about a host in a new temporary folder on every
run. Set it yourself for a manual test start that should stay quiet.

After changing `loader/`, the build script or `docs/images/icon.png`, rebuild on
Windows with Rust/MSVC and the Windows SDK installed:

```powershell
python tools/build_loader.py
python tools/build_loader.py --check
cargo fmt --manifest-path loader/Cargo.toml --check
cargo clippy --manifest-path loader/Cargo.toml --locked --all-targets -- -D warnings
cargo test --manifest-path loader/Cargo.toml --locked
python -m unittest discover -s tests -p test_loader.py -v
```

Commit the template and its JSON fingerprint with the source change. The
fingerprint covers the host sources/build instructions/icon, normalizes text line
endings, and checks the binary digest. CI checks freshness and tests Rust and the
actual host on Python 3.11–3.14; packaging reuses the template instead of recompiling
it for every app release. The binary has no third-party Rust dependencies.
The build uses the installed PySide6 to embed smoothly scaled icon images from
16 to 256 pixels, including common Windows display-scaling sizes.

Runtime setup copies it to `~/.local/bin/winlauncher.exe` and records the
interpreter, DLL and package paths in `winlauncher.cfg` beside it. The actual host's image
path identifies it; `sys.executable` intentionally remains Python. Tests isolate
PATH and Startup changes, exercise Unicode/quoting, venvs, Qt and Python children,
replace a running host, and cover legacy start → pending update → host → Restart.
On Windows, Qt's process pipes need a normal desktop process environment; a
restricted sandbox may reject them before process creation.
Host tests clear `PYTHONFAULTHANDLER` in windowless children because CPython's
startup fault handler requires stderr; the parent test suite keeps crash diagnostics.

Never modify the executable after the build, in the application or in a test: each
variant is an unsigned program no virus scanner has seen before, and their cloud
protection may call it a trojan. If a scanner flags the shipped file, report it as a
false positive (Microsoft: <https://www.microsoft.com/wdsi/filesubmission>); the
report covers every installation because the file is the same everywhere. A rebuild
starts without reputation, so rebuild only for a real change.

## Test scope

The Python suite uses `unittest` discovery. Run a focused check with
`python -m unittest discover -s tests -k test_catalog_repairs`. Use
`tests/catalog_support.py` for isolated SQLite catalogs, `tests/ui_support.py`
for offscreen controller flows and `tests/plugin_support.py` for plugin fixtures.
A regression belongs at the lowest level that can reproduce it. Use a GUI flow
when the behavior depends on focus, event order, selection or signal delivery.

The native parity matrix compares candidates and rankings across both engines.
Every distinct parsed query exercises its normal plan. Representative queries
also cross the sort, matching, scoring and result-limit options. Parser tests
cover equivalent spellings. Real local Git repositories exercise update and
conflict behavior. Publication and notification decisions use local responses.

## Search performance

`tools\benchmark_search.py` times a fixed list of queries against a catalog file
and splits candidate selection into the literal and the fuzzy pass. Run it on a
copy of your catalog, since opening a catalog may upgrade its schema; it prints
only counts and times:

```powershell
python tools\benchmark_search.py COPY\catalog.sqlite3 --settings COPY\settings.json
```

Median times on a real catalog of 91,539 entries (85k files, 5.5k folders, 657
apps) with 60 results, before and after the memory index and name-only short
terms:

| Query | Before | After | Query | Before | After |
| --- | ---: | ---: | --- | ---: | ---: |
| `d` | 161 ms | 17 ms | `steuer bescheid` | 45 ms | 12 ms |
| `do` | 161 ms | 26 ms | `*.pdf` | 54 ms | 16 ms |
| `dok` | 68 ms | 27 ms | `ext:pdf rech` | 40 ms | 15 ms |
| `dokumente` | 68 ms | 27 ms | `projekt` | 40 ms | 9 ms |
| `rechnung` | 50 ms | 15 ms | `a b` | 183 ms | 32 ms |
| `rechnung 2024` | 42 ms | 10 ms | `readme` | 48 ms | 22 ms |
| `ärzt` | 36 ms | 6 ms | `xyzzyq` | 34 ms | 4 ms |
| `vsc` | 55 ms | 23 ms | | | |

The fuzzy pass used to scan the whole table on every keystroke (about 38 ms); in
memory it takes about 3 ms, and most of the remaining time is ranking and the
exclusion checks of kept hits. The memory index takes 30 MiB for this catalog
and reloads in about 100 ms after a catalog change.

### Repeated Explorer searches

Use `python tools\benchmark.py --engine native --explorer --entries 5000`
to create and remove 5,000 empty files in a temporary local directory. The
benchmark measures five searches per case after loading the catalog. A cold
run clears the listing before each search. A warm run allows reuse for one
second. Neither mode flushes the operating system's filesystem cache.

| Engine | Search | Cold median | Warm median | Results |
| --- | --- | ---: | ---: | ---: |
| Rust | `report` | 83.42 ms | 9.32 ms | 60 |
| Rust | `missing` | 85.61 ms | 12.37 ms | 0 |
| Python | `report` | 120.00 ms | 50.51 ms | 60 |
| Python | `missing` | 148.15 ms | 79.94 ms | 0 |

These are local Windows measurements with Python 3.12. Use `--engine python`
for the fallback. File counts, storage and antivirus activity affect the timings.

### Plugin timings in the log

`winlauncher.log` in the data folder answers "which plugin makes it slow":

- `Search finished: ... plugins=jira=42.1ms/6000items/60hits,telegram=0.3ms/12items/12hits`
  — every search, each plugin's ranking time, the items it looked at and its hits;
  `jira=left-out` for a plugin over the time limit.
- `Plugin jira refreshed: items=6000 plugin_ms=2100 validate_ms=40 cache_ms=90
  prepare_ms=20 total_ms=2250` — `plugin_ms` is the plugin's own code, the rest is
  WinLauncher's work with its items. `refresh started`, `refresh cancelled` and
  `cached items loaded` frame it.
- `Plugin jira left out of ordinary searches: ...` (warning) and `... is tried in
  ordinary searches again` when its items change.
- `UI event loop delayed: 420 ms search_running=... indexing=... plugins_refreshing=jira`
  — the GUI thread stalled, and what ran meanwhile.

Measured on Windows with Python 3.12.1 and PySide6 6.11.1, using 2,170 synthetic
tickets with three keywords each, 60 results and nine repetitions per query:

| Query | 0.15.0 median | 0.15.1 median |
| --- | ---: | ---: |
| `sl` | 74 ms | 33 ms |
| `sleep` | 55 ms | 21 ms |
| `timeout` | 60 ms | 7 ms |
| `connection` | 272 ms | 60 ms |

The same mixed-query workload ran on a worker while a 2 ms Qt timer measured GUI
event delivery: its largest gap fell from 33 ms to 8.5 ms. A faster ranking alone
does not prove responsiveness: `sleep(0)` checkpoints can starve Qt's Python
callbacks, so check event delivery as well as elapsed search time. These timings
depend on the data and CPU; some queries still exceed the default 30 ms budget.
Preparing the fuzzy layouts adds about 100 ms per refresh and 15 MiB of retained
Python memory for this corpus; cache preparation runs on a background worker.

### Startup and crashes in the log

- `Startup timings: imports=3180ms application=90ms launcher_repair=40ms
  settings_keyboard=10ms catalog=20ms window=300ms services=200ms first_idle=500ms
  total=4340ms uptime=54s`. `imports` reaches back to the process's creation, and
  `uptime` tells a slow WinLauncher from Windows starting it late after a boot.
- `settings_keyboard` ends when the listener thread has started. Its own
  `Keyboard ready` line reports when the shortcuts are registered. For a recognized
  shortcut, `Show requested` includes the wait for the UI thread in `dispatch_ms`.
- `Plugin startup finished: total_ms=...` measures the background work including
  reading and preparing cached results. `Plugins found: ... entry_points_ms=900
  total_ms=1400` and `Plugin file imported: ... elapsed_ms=120` break down discovery.
  Plugin startup overlaps other work and can finish after `first_idle`.
- The initial full scan runs in the background and can outlast `first_idle`.
  Each full scan logs `Full scan preparation` with separate times for Store apps,
  Windows tools and the registry. Each `Full scan root` line gives the root path,
  entries visited and skipped, and wall time including batches written during
  that walk. The `Full scan` summary reports `scan_ms` through catalog publication
  and `total_ms` for the whole worker job, including preparation and the final
  catalog count. File and subtree repairs omit these timing lines.
- `The previous run ended without a clean exit; native faults it recorded...` (error)
  carries the `faulthandler` stacks of a crash. Without it, a log ending in mid-work
  usually means Windows shut down: the application then writes no `WinLauncher stopping`.

## GitHub builds and releases

CI enables `PYTHONFAULTHANDLER=1` for native crash tracebacks. To investigate a
local Windows/COM process abort, run `python -X faulthandler -m unittest discover
-s tests -v`; an isolated successful rerun does not establish the cause of a crash.

[CI](https://github.com/bjspi/WinLauncher/actions/workflows/ci.yml) runs on pushes to
`main`, pull requests and manual dispatch. It checks Python style, Rust formatting
and Clippy. Python 3.12 runs the full Windows suite with each engine and in
automatic mode without the extension. Python 3.11, 3.13 and 3.14 run focused
wheel, Unicode, search, path and startup checks. CI also runs the Qt and
keyboard smoke test and verifies the Python wheel, source distribution and
Windows x64 Rust wheel. Download them from the run's
`winlauncher-windows-packages` artifact.
Independent jobs run in parallel: the Rust wheel is compiled once, with a cache,
and every Rust test job installs that wheel. A commit message containing
`[skip ci]` pushes without starting CI.

Pushing a `v*` tag publishes a GitHub Release once the CI run of the tagged commit
passed, attaching that run's packages and a clean source ZIP; it builds and tests
nothing again. Push `main` first, so that run exists. The tag must match
`winlauncher/__init__.py`, `pyproject.toml`, `native/pyproject.toml` and
`native/Cargo.toml` (for example `v0.2.2`), and the `rust` extra in `pyproject.toml`
must point to that release's native wheel. Install both wheels from a release
with `python -m pip install <python-wheel> <native-wheel>` to enable Rust without
installing a compiler. Source ZIPs retain `native/` for local builds.

The release's text comes from its commits: `tools/release_notes.py` puts the summary
of the `Release X.Y.Z: <summary>` commit on top and lists every other commit since
the previous tag with its subject and description. So a commit message is written
for users, too. Preview it with `python tools/release_notes.py v0.2.2`.

For example, publish version 0.2.2 from a clean, committed checkout with:

```powershell
git push origin main
git tag -a v0.2.2 -m "WinLauncher 0.2.2"
git push origin v0.2.2
```

The finished release appears under [Releases](https://github.com/bjspi/WinLauncher/releases).
