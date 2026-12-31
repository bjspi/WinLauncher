# Architecture

## Domain boundaries

WinLauncher is organized around catalog indexing, filesystem change monitoring,
query parsing, filtering, text matching, ranking, platform integration and UI state.
Value objects carry intent and policy; adapters own I/O. There is no service
locator, dependency-injection framework or shared database connection. The
controller composes the application explicitly.

```mermaid
flowchart TD
    Window[LauncherWindow search bar and SettingsDialog] -->|intents| Controller[LauncherController: composition]
    Tray[TrayMenu] -->|intents| Controller
    Keys[KeyboardListener and ExplorerTracker] -->|KeyboardIntent queue| Input[KeyboardInput]
    Input --> Window
    Watch[DirectoryWatcher] -->|WatchEvent queue| Folders[FolderWatch]
    Folders --> Scheduler
    Scheduler --> Reports[IndexStatus]
    Reports --> Status
    Reports --> Session
    Controller --> Session[SearchSession: debounce, cancel, Enter]
    Controller --> Scheduler[IndexScheduler: one job at a time]
    Controller --> Status[StatusBoard: activity and problems]
    Session --> Search[SearchService]
    Scheduler --> Index[CatalogIndexer]
    Search --> Candidates[candidates: query to SQL]
    Search --> Ranking[ranking: filters, matching, personalization, priority]
    Index --> Rules[ExclusionPolicy and PriorityPolicy]
    Search --> Rules
    Candidates --> Store[CatalogStore: SQLite]
    Index --> Store
    Window --> Results[ResultActions] --> Actions[ItemActions] --> Store
    Session --> Results
    Actions --> Shell[Windows shell]
```

| Module | Responsibility |
| --- | --- |
| `catalog/model.py` | Catalog values, `CatalogSource`, path identity (`path_key`) versus search normalization (`normalize`) |
| `catalog/exclusions.py` | Excluded paths, file/folder patterns and marker files, cached per operation |
| `catalog/exclusion_preview.py` | Cancellable catalog-only evaluation of a proposed pattern, exact totals and bounded tree sample |
| `catalog/priority.py` | Search classes (ignored/low/normal/high) and numeric boosts |
| `catalog/sources.py` | Which trees the catalog owns and which source owns a path |
| `catalog/indexer.py` | Scan policy, traversal, staging, reporting and publication decisions |
| `catalog/store.py` | SQLite schema and migration, staged snapshots, usage and favorites |
| `catalog/storage.py` | Whether a path's data can be reached now: bounded drive and share probes, cloud placeholders |
| `search/query.py` | The immutable parsed `SearchQuery` |
| `search/query_parser.py` | Tokenizing, recognized filters, value parsing and validation |
| `search/filters.py` | Structured eligibility: type, extension, scope, exclusions, dates |
| `search/matching.py` | Text match quality, ordered folder matching and fuzzy alignment |
| `search/ranking.py` | Eligibility, text relevance, personalization, configured priority, explanation |
| `search/candidates.py` | Query-to-SQL translation for the literal and fuzzy candidate passes |
| `search/memory_index.py` | What the Rust memory index loads and the candidate plans it evaluates |
| `search/service.py` | Streaming candidates into a bounded best-hits heap |
| `search/explorer.py` | Live directory reads and a local listing shared by consecutive keystrokes |
| `search/folder_only.py` | Whether the catalog leaves out a searched folder's subfolders, and why |
| `search/on_demand.py` | Reading those subfolders for one search session, with its limits |
| `catalog/analysis.py` | Where the catalog piles up unopened entries, and suggestions to thin it out |
| `search/syntax_help.py` | `?` queries: the search syntax and the user's keywords as help rows |
| `search/commands.py` | Explorer tool hits bound to their folder, title/alias matching and ranking |
| `settings.py` | Validated settings value object and atomic JSON file, also as an export; search folder depths |
| `actions.py` | Open, reveal, own menu command and favorite use cases; only successful opens are learned |
| `commands.py` | The user's context-menu commands and their command lines |
| `connectivity.py`, `platform/connectivity.py` | Immutable internet hints; Windows Network List Manager and an HTTPS request to Google's HTTP 204 endpoint |
| `plugins/api.py` | The plugin interface: `Plugin`, `PluginItem`, `PluginContext`, options and commands |
| `plugins/registry.py` | Loads the own plugins folder, activated plugin folders and entry points; `PluginSource` |
| `plugins/folders.py` | Plugin folders on disk: `plugin.toml` manifests and the three layouts of a source |
| `plugins/encoding.py` | Plugin files and tool output in UTF-8 or Windows-1252, whichever they were written in |
| `plugins/sources.py` | Plugin sources: remote clones, local folders, what they offer, install and uninstall |
| `plugins/packages.py` | A plugin's Python packages, installed with pipx or pip into WinLauncher's environment |
| `plugins/host.py` | Plugin discovery results, configuration and a shared interface for the UI |
| `plugins/listing.py` | Per-plugin state, contexts, refresh locking, validation and cache publication |
| `plugins/queries.py` | Ordinary, keyword and live queries, search timing, tips and answers |
| `plugins/actions.py` | Opening, previews, exclusion, context actions and settings commands |
| `plugins/cache.py`, `atomic.py` | Versioned plugin listings and the atomic text writer also used for settings |
| `plugins/budget.py` | Times each plugin's ranking; leaves plugins over the time limit out of ordinary searches |
| `plugins/search.py` | Plugin keywords, which queries plugins answer, item ranking, merging with file hits |
| `platform/` | Win32 bindings, keyboard hook, Explorer COM, directory watching, shell, autostart |
| `platform/launcher.py`, `loader/` | Branded Windows process, its per-installation configuration, PATH migration and application commands |
| `platform/shortcuts.py` | Folders of generated shortcuts the catalog indexes; `store_apps.py` and `windows_tools.py` fill them |
| `platform/windows_tools.py` | Control Panel tasks, Settings app pages, consoles, system programs and virtual shell folders, named by Windows |
| `platform/known_folders.py` | Windows known folders: registered `shell:` names, their locations and the `%NAME%` folders |
| `platform/file_dialog.py` | Quick Switch: read an Open/Save dialog's folder and drive its file-name box |
| `ui/controller.py` | Application startup and shutdown, service wiring, settings and exclusion dialogs |
| `ui/platform_events.py` | Keyboard and filesystem event queues, listener lifetimes and repair requests |
| `ui/index_status.py` | Scan progress, catalog counts, index warm-up and the status dialog |
| `ui/on_demand.py` | The one folder read on demand for the current search, and its progress |
| `ui/search_session.py` | Search timing, cancellation and pending actions. Resolves Ctrl+Shift+Enter against the current query before choosing an app launch or a menu command |
| `ui/result_actions.py` | Result launches, Explorer selection, previews, favorites and history |
| `ui/window.py`, `ui/bar_widgets.py` | Launcher layout, query state, kind filters and calculator row |
| `ui/bar_messages.py` | What the bar says besides its results: messages in their place, their summary, confirmations and indexing activity |
| `ui/bar_input.py` | Keyboard shortcuts, clicks, folder navigation and Explorer selection signals |
| `ui/bar_focus.py`, `ui/bar_geometry.py` | Activation, auto-hide, sizing, positioning and Explorer docking |
| `ui/bar_preview.py` | Showing the preview pane and following the current result |
| `ui/result_list.py`, `ui/result_menu.py` | Result rendering, selection and actions bound to the clicked row |
| `ui/settings.py` | Which pages Settings has, and combining their edits |
| `ui/settings_navigation.py`, `ui/settings_sidebar.py` | The page list, building a page when first shown, the plugins' pages, opening a found setting; the frame around the list |
| `ui/settings_widgets.py`, `ui/remembered_size.py` | Page layout, the notes below invalid fields and the save status; the window's size between openings |
| `ui/settings_pages.py`, `ui/folder_settings.py`, `ui/shortcuts_page.py` | Page-specific controls and values, catalog analysis and suggestions, the list of shortcuts |
| `ui/entry_editor.py`, `ui/websites.py`, `ui/commands.py` | The list with a form of the Websites and Commands pages, and what each adds to it |
| `ui/undo_remove.py` | Remove and Undo remove for every list in Settings |
| `ui/settings_edits.py` | Edit timers, saving what is valid, validation feedback, export and import |
| `ui/settings_changes.py` | Applying saved settings to the affected services and syncing the Startup shortcut |
| `ui/folder_list.py`, `ui/ranking_settings.py` | Folder drops and depth controls; folder priorities with level and boost, the advanced rules' JSON |
| `ui/updater.py`, `ui/release_updates.py` | Release checks and Git operations, tray notices and update dialogs |
| `ui/preview.py` | Alt+P's preview: bounded loading of images, PDF pages, Markdown, code colored by Pygments, text and folders off the GUI thread, plugin items' own previews, and its pane |
| `platform/shell_menu.py` | Explorer's classic context menu for a result, through the shell's COM vtables |
| `ui/plugins.py`, `ui/plugin_settings.py` | Plugin refresh timers, questions from plugin workers, item icons, the Plugins page with a page per plugin below it |
| `ui/answers.py` | Asks the plugins that answer typed text, on their own worker, for the calculator's row |
| `ui/stall_tracer.py` | Logs the GUI thread's stack in the middle of an event-loop stall |
| `ui/garbage.py` | Runs Python's cycle collector on the GUI thread only |
| `ui/settings_search.py` | Settings' search field: pages and every titled card row, the result list that replaces the page list, opening a row |
| `ui/welcome.py` | The first start's introduction: shortcuts, folders, tips, Start with Windows |
| `ui/plugin_dialogs.py`, `ui/option_editors.py` | The checklist and form a plugin command shows; the option editors forms share with the settings cards |
| `ui/plugin_sources.py`, `ui/source_settings.py` | Periodic source checks, update notices, installs and activations; the Plugins page: what sources offer, and the sources |
| `ui/` | Search bar window, result icons and highlighting, settings, exclusion picker and About dialogs, tray, status, search session, index scheduler, release updater, worker delivery |
| `ui/widgets.py` | The settings look: animated switches, number fields, choice boxes, cards with setting rows |
| `ui/line_icons.py`, `ui/file_pickers.py`, `ui/info_dialog.py` | Tinted line icons; file and folder pickers; the dialog behind messages, facts and forms |
| `ui/bar_placement.py` | The launcher bar's remembered widths and relative position, shared by its menu, the tray and Settings; the window records them when a Windows move or resize loop ends |
| `ui/dialogs.py` | Modal ownership, hiding the bar for application-wide dialogs, and foreground activation; blocked launcher summons return to the active dialog |
| `ui/theme.py` | Light and dark colors, the stylesheet built from them, following the Windows color scheme; painters read `colors()` and refresh kept icons on `Theme.changed` |
| `platform/git.py` | Read-only git queries for self-updating a source checkout |
| `releases.py` | Release tags, installation kinds and their update commands |
| `install.py` | The reinstall that finishes a checkout update, or repairs a missing or old engine, at the next start |
| `__main__.py` | CLI, logging, crash logging, per-data-directory single instance and restart handover |
| `crash_report.py` | Native crashes: `faulthandler` stacks in `crash.log`, moved into the log at the next start |
| `platform/startup_timing.py` | One log line with the time of each startup phase, from process creation on |

The catalog and search packages are independent of Qt. The storage adapter
uses Win32 to identify network drives and cloud placeholders. Tests use
temporary SQLite catalogs and ordinary filesystem fixtures. The search package
translates queries into SQL itself (`candidates.py`), so the catalog store does not
depend on the query language.

`PluginScheduler` polls connectivity on the dedicated `NETWORK` worker pool,
separate from plugin calls, and publishes immutable observations on `PluginHost`.
`PluginContext.internet()` reads the current observation without I/O or Qt access.
The optional offline pause guards automatic scheduling and the worker entry point;
manual plugin actions bypass it. Connectivity recovery reschedules enabled plugins.

### Settings page lifecycle

`SettingsDialog` names the pages as `PageSpec`s; `SettingsNavigation` builds General
at startup and each other page when selected, an `UnbuiltPage` holding its place
until then. Searching settings explicitly builds all pages to index their labels
and the `search_words` their rows declare.
During plugin discovery the Plugins page shows a loading message. When discovery
finishes, the navigation inserts the individual plugin pages and refreshes any
visible settings search without losing edits.
Looking up an unknown attribute has no effect on page construction.
`read_settings()` starts with the saved settings and applies values from built
pages only. `read_edits()` does the same for each reader of a page on its own, so an
invalid field holds back only what is read with it; its `FieldNote` says why.
`SettingsEdits` saves the valid edits, flushes pending ones on close and names
the problems in the footer. `SettingsChanges` compares saved values to decide which
listeners and schedules to restart.

## Windows application host

On Windows x64, the version-independent Rust host loads the existing CPython DLL
and calls `Py_Main` in its own process. Qt therefore owns a tray icon belonging to
`winlauncher.exe`, whose icon and file description identify WinLauncher. The host
has no dependency on the optional Rust search engine or on a particular Python
minor version. Its checked-in binary and source fingerprint ship as package data;
source installs need no compiler, and app releases reuse the same host binary.

`platform/launcher.py` copies it unchanged into the user's `.local/bin` (or
`XDG_BIN_HOME`) and writes `winlauncher.cfg` beside it, which names the real
interpreter, base Python DLL and package directory, like Python's `pyvenv.cfg`. The
executable is never modified and stays identical on every computer, so its reputation
and a false-positive report to a virus scanner's vendor apply to all of them. Up to
0.28 the paths were resources written into each copy, an unsigned program unknown
everywhere else; Windows Defender's cloud protection once quarantined those as
`Bearfoos.A!ml`. `_host_resources` still reads such a host, to replace it only when
it belongs to this installation.
CPython's `__PYVENV_LAUNCHER__` preserves the real environment's `sys.executable`;
pip and Python subprocesses use that interpreter. Application starts use
`application_command` instead. The GUI host forwards arguments without shell
parsing, and Python's exit code becomes the process exit code.

The elected instance finishes a pending update, installs or refreshes the host,
installs the Start-menu shortcut through `platform/startup.py`, migrates an owned
Startup shortcut, and hands a legacy Python start to the host. The Start-menu link
uses `--show` and remains available when automatic startup is disabled; it is
installed even when the host is not, then starting Python until the host exists.
The replacement waits for the same data-directory lock. Migration preserves the
shortcut's original arguments and custom data directory, never enables absent
autostart, and never replaces an unrelated command or shortcut. Updating a running
host renames the old image aside; later starts remove it after Windows releases it.
A moved Python only rewrites the configuration.
An installation failure is logged and the Python application remains usable.

## Catalog indexing

One scan is split along its responsibilities:

- `_EntryRules` decides whether an entry belongs in the catalog: links and offline
  folders, exclusions and ignored priorities. A scoped scan applies the same rules
  to every ancestor up to its source root (`allows_scope`). Disk errors propagate.
- `_ScanSession` walks directories with a local pending-folder list. It counts
  visits for progress independently of SQLite batches. For ordinary sources,
  `ExclusionPolicy` normalizes the parent once per listing and matches names
  from `os.scandir` before path construction and metadata lookup. Even excluded
  names can mark a code project. Application sources keep their exemption from
  file patterns. Ranking rules run during indexing only if a rule can ignore items.
- For full scans and on-demand reading, `ScanPacer` compares the worker's
  `time.thread_time()` with elapsed time at visit boundaries about every 50 ms,
  including excluded entries.
  When CPU usage exceeds the target, it waits on the cancellation event for the
  remaining time, at most 50 ms. All pauses precede the live SQLite write transaction.
- `catalog/long_paths.py` gives every `stat`/`lstat`/`scandir` call the
  extended-length form for paths of 240 characters or more and turns entry paths
  back into ordinary ones, so the catalog never stores the `\\?\` prefix.
- `_StagedRows` batches accepted items (500 per batch) into a private temporary table.
- `_ScanOutcome` records skips, error messages, paths whose old rows must survive,
  and unavailable sources.
- `CatalogIndexer` decides what a completed scan replaces: a full publication,
  one subtree, or an exact set of files.

A cancelled scan returns before publication, so the previous catalog stays
unchanged. An unreadable path keeps its previous rows while readable siblings still
refresh and delete. A wholly unavailable source keeps its previous snapshot. Index
marker probe failures preserve old rows; search fails closed on the same failure.
When an Explorer scope contains other configured sources, the scan keeps their
rows and indexing modes instead of taking ownership. An explicitly chosen root may
be a junction; links below a root are never followed.

WAL lets searches read while a scan stages. Each operation owns its SQLite
connection. Schema version 3 migrates versions 1 and 2 in one transaction, merging
alternate Windows path spellings without losing launches or favorites. Version 4
adds `catalog_version`: a random catalog id and a generation that triggers
increment on every insert, update and delete in `entries` (about 1% of a full
publish), so the Rust memory index can tell whether its copy is current. Version 5 drops
the FTS5 trigram index, which took about two thirds of the file (120 MB of a
72,000-entry catalog went to 40 MB), and the unique index on `path`, which the
one on `path_key` makes redundant. The file uses `auto_vacuum=INCREMENTAL`: a
publication that leaves more than `FREE_PAGES_KEPT` free pages returns them to
the file system, so removing a source shrinks the file. Identity uses absolute
paths with nonexpanding uppercase mapping; search uses NFC/casefold without
accents. Version 6 recomputes the stored search text from each path for that.

## Search execution

`parse_query` collects tokens into a mutable draft; each recognized filter is one
assignment with its own value parser and user-facing error message. `build`
validates once and returns the frozen `SearchQuery`. Unknown `key:value` tokens and
Windows paths remain search text.

`read_candidates` builds SQL with `_CandidateFilter`, which keeps every clause
together with its parameters and with the same condition as a plan node for the
Rust memory index. The literal pass matches each term with `LIKE` as a substring
of the name or, for wildcards and terms of `MIN_PATH_TERM_LENGTH` or more
characters, of the path. The fuzzy pass matches subsequences and excludes
everything the literal pass returned. Both passes are
supersets of the domain matcher; `rank` makes the final decision:

1. Structured filters and ignored priority decide eligibility.
2. Ordered folder matching and per-term text matching decide text relevance.
3. Combined scoring adds bounded personalization and configured priority.
4. The priority band (promoted, normal, fallback) and an explanation are attached.

Ranking weights are named module constants. A `Ranker` prepares one query
(filters, scope identity, timestamp) and ranks many candidates. Candidates are
plain catalog rows with the stored normalized text; `Path` objects and hits are
created only for displayed results. `SearchService` streams candidates into a
bounded heap; once it is full, a candidate whose best possible sort key cannot
beat the weakest kept hit is skipped before text matching, and disk-based marker
checks run only for hits that would be kept. Empty default queries (optionally with a type filter) read only
learned items through the path identity index.

The window's scope chip, set by an Explorer session or by Tab on a folder row,
always produces an `explorer` query: live direct entries first, then catalog
matches below (`SearchService._search_live_folder`). The window owns the
keys and the chip; `ui/search_session.py` only reads `window.scope`. `in:` takes the
same way when the catalog cannot answer for its folder, so every search in a folder runs
on the Explorer pool.

All live listings share one exclusion rule, `ExclusionPolicy.allows_listed`. Whether a
search leaves out its folder's subfolders, and why, is decided once per search by
`search/folder_only.py` on the worker, since it probes marker files. The answer also
skips the pointless catalog pass, and `SearchOutcome` carries it with the hits to the
chip, the footer and the no-matches message.

In that case the launcher's chip and `in:` read the subfolders on demand.
`ui/on_demand.py` owns the one `FolderWalk` and runs it on the `WALK` pool; the walk
appends to a list that searches copy, so neither waits for the other, and
`SearchService.outcome` ranks that copy instead of the catalog. `SearchSession` starts
the walk once a result says that the catalog cannot answer, and drops it with the scope.
`SearchOutcome.walk` is the progress the hits include, taken before the copy, so "no
matches" never claims more than was searched, and a search is repeated only if it misses
something. The walk ends for its readers only once its last entries are in the list, so
an ended walk never grows. The footer shows the walk's own, newer progress. With
`on_demand_keep`, `OnDemandSearch.kept` holds finished walks: the first search in such a
folder uses the kept rows, and the new walk that starts after it shows them to searches
until it ends and swaps in its own. Content searches leave kept rows out. Dropping a walk
frees its entries because idle workers release their last job. Live entries are kept as
`CandidateRow` tuples: 200,000 objects would hold up the cycle collector, which runs on
the GUI thread.

A dedicated Explorer pool keeps a stalled directory read out of the catalog
search queue. Each search service can reuse one local listing. It checks the
folder timestamp before and after the read and before each reuse. A generation
counter prevents a late worker from restoring a discarded listing. The lock
protects only cache state. Directory I/O and ranking run outside the lock.
Direct rows from SQLite are excluded before the subfolder heap fills. If
low-priority folders could crowd ordinary files out of a full heap, a second
pass excludes low-priority rules before the two groups are combined.

`ui/result_rows.py` turns hits into display rows; plugin `breadcrumbs` become
`ResultRow.location_parts`, which the row delegate shortens by whole parts
(`shortened_breadcrumbs`) before eliding characters. Item `chips` carry a
`ChipTone`, not a color; the delegate maps tones to theme colors when painting.

Explorer tools reuse `MenuCommand` configuration and command expansion. Before
dispatching a search, `SearchSession` captures a command folder only for a real
Explorer session with plain name-search input; `query.explorer` also describes
Tab scopes and is not sufficient. The worker matches opted-in commands through
`search/commands.py` and inserts their `CommandHit` group before direct entries
or between direct and deeper entries according to `explorer_tools_first`, then
applies the combined result limit. No command search code reads UI state or
changes the catalog or either search engine.

Tool matching defaults to contiguous title/alias text. `explorer_tools_fuzzy`
opts tools into the shared matcher's abbreviation and fuzzy passes independently
of file matching; the session passes the flag to `search_commands` without
changing the file query.

`CommandHit` holds the command, captured folder, configuration position and score.
Its equality ignores score so row selection survives ranking changes, while
separate configured commands retain separate identities. Search results also
carry the command folder: Enter and selection preservation distinguish identical
queries with different Explorer tool contexts. Tool rows have no `file_hit`;
selecting one cancels a queued Explorer preview. `ResultActions` dispatches them
through `ItemActions.run_folder_command`, which always passes the captured folder
to the shell, even if it disappeared, rather than interpreting it as a file and
using its parent. Icons reuse the context menu's cache. Copy and drag expose the
expanded command as text, and file-only actions remain unavailable.

## Rust search engine

Absolute paths and explicit environment/home shortcuts are handled first by
`search/navigation.py`. `query_parser._navigation_target` decides syntactically,
for parsing and syntax highlighting alike, whether the input is one navigation
path. Exact targets are read without enumerating their parent; browsing and
prefix completion enumerate only one directory, with the existing
priority/ranking rules and result limits. Exclusions apply only to the entries of a
listed folder, never to what was typed.
No catalog or Rust candidate read is needed. Navigation runs on its own `NAVIGATION` worker pool, and
`storage.drive_state` waits only a bounded time for a drive or share root on a
daemon thread, so a dead network share delays neither catalog searches nor a
worker for long.

The same probe guards every other place a dead server could stall. There is at
most one check per root, and every caller waits only until that check's
deadline, so after one timeout the next questions are answered at once. Result
actions and shell launches fail with "does not respond" instead of holding the
single `ACTION` worker. The missing-file check after a search skips drives that do
not answer, because Windows reports a dead server's files as not found. Windows'
own context menu has to open on the GUI thread, so an `ACTION` job asks the drive
first and the menu opens when it answers. The Exclude dialog takes a result's kind
from the catalog instead of the disk.
`SearchHit.label` carries the `%NAME%` or `shell:Name` title of named targets to
`ui/result_rows.py`; identity and actions use the real target. The names come from
the platform layer as `navigation.FolderNames`, which the controller asks for on
the navigation worker (`known_folders.variable_folders`, `shell.shell_folders`).

`search/native_engine.py` imports the extension once (`native_availability`),
checks `API_VERSION` and selects the Unicode tables of the running interpreter
with `use_unicode(unicodedata.unidata_version)`. The reason it is unavailable is
shown in the search bar. `WINLAUNCHER_SEARCH_ENGINE=auto|python|native` selects the
engine for tests and diagnostics. The adapter builds one query specification and
one dict-based priority specification from the Python domain objects, and
reconstructs only the kept `Candidate`/`Ranking` objects. The Python loop in
`SearchService._rank_python` remains the reference and the fallback; execution
failures are logged once per exception type, and `native` re-raises them.

The separate `native/` maturin distribution exports `rank_rows` (Python-fetched
rows), `rank_sqlite` (read-only SQLite, WAL, 15-second busy
timeout) and `rank_catalog` (the memory index, the default phase). All share
matching, priorities, ranking, bounds and a bounded heap. `candidate_sql`
remains the sole SQL builder. For `rank_sqlite`, literal and fuzzy statements
are combined with ordered `UNION ALL`, renamed named parameters and one heap;
the native SQLite reader holds one read transaction. No indexing or UI code moves.

### Memory index

Candidate SQL cannot use an index for `LIKE '%term%'` or the fuzzy pass's
`name LIKE '%a%b%c%'`, so each search scans the whole entries table: about
45 ms per keystroke on a 91,500-entry catalog. `native/src/catalog.rs` keeps a
read-only copy of every entry column a candidate row needs (rowid, path, path
key, kind, name, search path, extension, size, modified time, attributes,
application source) in contiguous text arenas, about 30 MiB for that catalog,
and `native/src/plan.rs` evaluates the candidate plan `_CandidateFilter` built
next to the SQL: `LIKE` with SQLite's semantics (`native/src/like.rs`, SIMD
substring search via `memchr`), comparisons, `IN`, `OR` and `NOT`. Launch
history and favorites
are small and change on every launch, so each search reads them fresh by rowid.
Both passes scan in rowid order; candidates borrow their text from the arenas
and only kept hits are copied. Parity tests check, for every query of the parity
matrix, that each pass selects exactly the rows of its candidate SQL and that
rankings equal the Python loop's; a randomized test compares `LIKE` with SQLite.

Freshness: every search opens a read transaction, reads `catalog_version` and
uses the copy only if it was loaded from exactly that id and generation. If not,
the search reloads the copy from its own snapshot (about 100 ms for 91,500
entries); while another thread reloads, a search does not wait but uses
`rank_sqlite`. The copy is one `Arc` in a mutex-guarded slot, so concurrent
searches share it and a reload swaps it whole; a separate lock admits one
reload at a time, and a search cancelled during a reload still finishes it for
the next search. `native_engine.warm_search_index(store)` (Rust
`warm_catalog`) reloads ahead of time. A worker runs it at startup and after
the last pending repair in a batch. A search during the batch still checks the
generation and can trigger a reload itself.
The copy assumes stable rowids. The incremental vacuum after a publication
keeps them; the one full VACUUM that converts a file from before version 5 may
renumber them, so it gives the catalog a new id.

Rust releases the GIL during ranking and SQLite reads. It reacquires it only for
the exclusion callback `(path, is_folder, from_application_source)`, after the
same eligibility, bound and heap checks as Python, and for filename rules it
cannot match natively. Atomic cancellation is checked on every candidate, every
1,024 memory-index entries and in SQLite's progress handler; a short-lived bridge forwards the existing Python `Event` every 5 ms.
Phase-one row conversion yields the GIL in batches. Cancellation returns no hits.

The abi3 wheel carries Unicode tables for Python 3.11 to 3.14 (Unicode 14.0, 15.0,
15.1 and 16.0): full casefold, character classes, canonical decompositions and
compositions, generated by `native/tools/generate_unicode.py` from each
interpreter's `unicodedata`. Rust implements NFC itself; per-version checksum
tests cover every scalar value and 60,000 generated strings. Search text then
drops combining marks (decompose, keep class 0, compose); each term's typed
spelling ranks matches whose case-folded path does not contain it lower. Sorting uses direct
full casefold without NFC, as Python does. Filename rules use `fancy-regex` for
ASCII names; for other names, or syntax Rust cannot match exactly, Rust calls the
rule's compiled Python pattern, so a search never switches engines midway.
Scores are added left to right in both engines and the personalization uses one
explicit log2 formula, because `sum()` and `math.log2` round differently across
Python versions. Parity tests compare scores, bands, reasons, order and callback sequence
against the Python loop and exercise every extension entry point.

## Search plugins

`PluginScheduler` queues discovery after keyboard dispatch on the first event
loop turn. A plugin worker imports modules, creates instances and prepares their
cached listings in a separate `PluginCatalog`. The GUI thread publishes it on the
shared `PluginHost` in one assignment, applies the latest settings and handles
any manual refresh requested meanwhile. `SearchSession` handles local searches
until the catalog arrives, then reinterprets the current query, including live
plugin keywords. The controller also asks answer plugins about the current text.

`plugins/` imports neither Qt nor Win32. `discover_plugins` loads every plugin of
the own plugins folder, then each plugin folder the user activated in a local
source, each `plugin.py` as a module of its own named after its folder; nothing
else is imported, so no plugin code runs before the user chose it. `Discovery`
collects the usable plugins, the problems to show and a `PluginSource` per id
(origin, module path, manifest version), which is all the settings page needs to
say where a plugin comes from. `plugin.toml` holds only what must be readable
without executing the plugin — its version, name, description and required
packages (`folders.py`); id, label, keywords, routes and options stay class
attributes, so there is one source of truth. Plugin files are loaded through a
loader of its own (`_PluginFileLoader`) that decodes them with `encoding.py`, so a
file saved as Windows-1252 runs instead of failing over an umlaut; it also writes
no `__pycache__` into plugin folders.

Copies of a plugin (`PluginCopy` in `Settings.plugin_copies`) are added
last by `Discovery.add_copy`: `type()` derives a subclass of the loaded plugin's
class that overrides `id`, `label` and the suggested keywords. Everything else
already keys on the id — settings, data folder, cache, state, the settings card —
so a copy needs no further support; `PluginHost.copy` tells the card what it
copies, and `forget_removed_copies` deletes the data folders of removed ones at
start. The id's `~` cannot occur in a plugin's own id.

A plugin's keywords map to a `KeywordTarget`: the plugin, and for a route's keyword
the route id. `PluginHost.keywords` builds that map from the settings, and a
`PluginQuery` carries the route, which `_rank` applies as a filter on the
prepared items before ranking, so a route costs no refresh of its own.

Matching a plugin's items is the same text matching the catalog uses, so a chat
named Anna ranks like a file named Anna and the scores can be merged. Its two
costs are kept off the keystroke exactly as the catalog keeps them off: the
normalized spellings, word forms and fuzzy layouts of an item are prepared once
per refresh (`SearchableItem`, built in `_set` only when the items are new ones).
The plugin worker prepares the same forms for cached items before publication.
Fuzzy scoring keeps word
starts and letter positions per name and visits only matching letter positions.
A candidate stream mirroring the candidate SQL uses a substring test for a literal
term and successive `str.find` calls for a fuzzy one, avoiding regex backtracking.
Filtering and matching share checkpoints: after about 5 ms of work, the worker
sleeps for 1 ms so Qt's Python callbacks can run. Cancellation is checked for
every item, even when the filter rejects all of them, and discards partial hits.
Each candidate test is a superset of `match_term`, checked by a
randomized parity test against ranking every item. This holds a few thousand items
per plugin inside a keystroke; far beyond that a plugin would need its own Rust
entry point, which is why plugin items are not in the catalog table: they have no
path, and every refresh would invalidate the memory index.

`PluginHost` creates one `PluginEntry` per plugin. `PluginQueries` and
`PluginActions` share those entries. A refresh replaces the entire immutable
tuple of items, so a concurrent search sees a complete listing. Each entry has
a lock shared by refreshes and commands. A refresh skips a busy plugin. Each successful refresh is
written to `<data>/plugin-data/<id>/items.json` with the plugin's version and
read back at start; items of another version are marked `outdated`, which the
scheduler refreshes at once. A
`PluginError` keeps the previous items; `SetupRequired` drops them and the cache.

`PluginScheduler` (`ui/plugins.py`) runs a `QTimer` per enabled plugin and submits
refreshes to the plugin pool (`TaskCategory.PLUGIN`, two workers), never to the
index or search pools. `apply()` keeps each plugin's settings as last applied and
refreshes a running plugin whose options changed; while a refresh runs, one more
follows it. Commands such as Sign in run there too; their dialogs (a line of
text, a checklist, a form, bundled as `CommandDialogs`) cross to the GUI thread
through `Questions`, a queued signal plus a `threading.Event` the worker waits on
(released at shutdown). The card asks `PluginHost.command_shown` on the GUI thread
which commands fit now (`PluginCommand.shown`, such as Sign in or Sign out),
whenever it shows its status.

The plugin API grows only by optional additions, so both generations of plugins
keep working: a new field or hook has a default that behaves as before it existed
(`PluginCommand.shown` absent shows the button always; `Plugin.search` is asked
only with `live_search` set), and `api.FEATURES` names each addition, so a new
plugin checks for it before relying on it and falls back to the older way on an
older WinLauncher. Names in `FEATURES` are never removed. `docs/plugins.md` lists
since when each exists.

A plugin item's own menu entries and Exclude… travel the same
way: the window asks the host for the item's `ItemMenu` when the menu opens, and the
scheduler runs the chosen entry on the plugin pool. `SearchSession`
asks the host: a plugin keyword makes a `PluginQuery` that only that plugin
answers; ordinary searches of words and dates (`plugins_answer`) merge plugin
hits into the file hits by the query's sort order (`hit_order`, matching
`ResultOrder`: band and score, or newest first, or by name) in `merge_hits`, with
the file engine's order preserved. `PluginIcons` loads
item images on the GUI thread (small local files), cropping avatars to circles
and painting initials when there is none.

Plugin sources come in two kinds, told apart by the text alone: a drive or share
path is local, anything else is a repository for git (`source_kind`). Both are
read by `folders.read_source`, which accepts a `catalog.toml` naming the plugins
folder, a single plugin folder, or a folder of them. Remote sources go through
git, so any host works and private ones authenticate with the user's own
credential helper; WinLauncher has no HTTP code of its own for them.
`PluginSources` (`plugins/sources.py`) keeps a shallow clone per remote source
under `<data>/plugin-sources`, named after the address plus a hash of it, updated
with `fetch --depth 1 origin HEAD` and `reset --hard`. Installing copies a plugin
folder from the clone into `<data>/plugins`: assembled as `_installing-<name>`
(the loader skips `_` names), swapped in by renaming, with an `installed-from.txt`
naming the source. That note is what makes a folder the source's to update or
uninstall, so a private plugin of the same name is never touched. Local sources
are read in place and never copied: activating a plugin adds its folder to the
`active_plugins` setting, which the loader reads at the next start.

`SourceWatcher` (`ui/plugin_sources.py`) runs every check, install, uninstall and
activation on its own one-worker pool (`TaskCategory.PLUGIN_SOURCE`): a stuck
plugin never delays it, and git never changes one clone twice at once. Install and
activation first install the plugin's `requires` with `packages.install_packages`
(`pipx inject` for a pipx installation, else pip on WinLauncher's interpreter), so
a failed package installation leaves nothing half installed. The watcher keeps
the last result per source, re-checks every 6 hours and when the saved list
changes, and announces each new version once. `SourceSection`
(`ui/source_settings.py`) holds activations as a pending settings edit, saved with
the others, and offers to save and restart after a change.

## Threads, scheduling and cancellation

`ui/exclusion_preview.py` presents a proposed rule as a read-only tree. The
controller passes its catalog and background tasks through the exclusion picker
and pattern editor. A preview uses the prefetch pool, the shared `ExclusionPolicy`
without marker I/O and the catalog's application-source identity. Closing sets
its cancellation event; late results and errors cannot touch the closed dialog.
The tree contains at most 2,000 affected entries plus their context ancestors;
the worker still counts all matches and yields periodically to keep input fluid.

Qt widgets live on the GUI thread. `BackgroundTasks` isolates catalog search,
Explorer listings, on-demand reading, direct navigation, indexing, prefetch, actions, previews,
network probes and the different plugin operations in dedicated pools.
`ui/tasks.py` defines the worker counts and delivers results through a
queued signal to callbacks on the GUI thread. Callbacks never
run inside `submit`. Its `WorkerPool` takes callables from a queue on daemon
threads instead of using a `ThreadPoolExecutor`, whose workers Python joins at
interpreter shutdown: one task that never returns — third-party plugin code on the
network, a hanging shell extension — would otherwise keep the process alive after
the window is gone, and the next start could not take over the instance lock.
Exceptions, including `BaseException`, belong to the future and reach the
category's failure callback.

`SearchSession` debounces typing, cancels the previous search, discards results of
abandoned searches by identity, and implements the Enter contract: Enter opens a
result of the query currently typed, waiting for its results when necessary.
Hidden windows do not rerun searches.

`IndexScheduler` runs one index job at a time. For a full scan it uses
`platform/background.py` to enter Windows thread background mode from application
preparation through publication. It leaves that mode before the worker takes
another job, even on cancellation or failure. If Windows declines the request,
the scan still runs with CPU pacing.

The scheduler runs a pending full scan first, then the broadest dirty folder,
then a batch of changed files. Repairs never postpone the single-shot periodic
full scan. While an Explorer-scoped session is
visible, full scans wait so its temporary snapshot survives. Changing indexing
settings cancels the running job, drops queued repairs and schedules a full scan.
The scheduler coalesces descendant changes within a folder while retaining
queued work below separately configured roots. UI-only settings restart nothing.

After reading settings, `KeyboardCapture` starts the listener before catalog and
window initialization. `KeyboardInput` drains the same queue once the bar is ready.
Qt receives explicit Windows symbol font fallbacks so startup can skip measuring
sample text at every size. The keyboard listener runs a Windows message loop with a `WH_KEYBOARD_LL`
hook and the Ctrl+Alt+Space hotkey. Its callback reads a cached Explorer context
maintained by a separate COM apartment thread and queues `KeyboardIntent` values.

Each `DirectoryWatcher` checks its root and exclusion markers on its own
thread. Stopping a monitor signals the threads and returns immediately. A
replacement monitor gets a fresh event queue so late events cannot trigger
repairs under new settings. Each thread owns its directory handle, event and buffer.
`_PendingRead` guarantees that an overlapped `ReadDirectoryChangesW` call is
cancelled and acknowledged by the kernel before its buffer can be released.
Notification batches become `FileChange` (exact metadata refresh) or
`FolderChange` (subtree reconciliation). Overflow repairs the root. A failing watch
reports `WatchFailed` once, retries every 30 seconds, and reports `WatchRestored`
when it works again; `FolderWatch` then queues a root repair because changes
during the outage were never reported.

## Platform integration

WinLauncher uses an out-of-process low-level keyboard hook, pointer-sized ctypes
declarations, and `Shell.Application` to resolve a filesystem folder. It accepts
typing only in a recognized Explorer file view and never injects code into Explorer.
After a dead key, the next key stays with Explorer so accent composition is not broken.

Quick Switch treats Open and Save dialogs of other programs like Explorer tabs.
The `ExplorerTracker` also resolves a focused dialog file list, reading the folder
from the dialog's breadcrumb toolbar text, and remembers the most recently focused
Explorer tab, whose folder it reads again while a dialog is in front. Both reach
the hook as cached values. `KeyboardInput` uses the `ViewKind` on `ExplorerTyping`
to open the compact bar. For a file dialog, `ResultActions` sends a chosen result
to `ItemActions.choose_in_dialog`. Ctrl+G queues a
`FolderJumpRequested`. `platform/file_dialog.py` drives the dialog on the action
worker with `WM_GETTEXT`, `WM_SETTEXT` and the default button's `WM_COMMAND`, all
with timeouts, so a hung dialog cannot block WinLauncher.

`StartupShortcut` manages only `WinLauncher.lnk` in the user's Startup known folder.
The shortcut file is the source of truth for the tray and the settings dialog. It
starts `pythonw.exe` of the running environment with
`-m winlauncher --background --data-dir <dir>`, quoted with `list2cmdline`, in the
directory that contains the `winlauncher` package (a source checkout root or
site-packages). Shortcuts without WinLauncher's description and arguments are
reported as unrelated and never changed. COM objects are released before the
apartment is uninitialized.

A per-data-directory `QLockFile` elects one primary process before it opens a
user-restricted local server. A second foreground start asks the primary to show
the launcher; a second `--background` start only confirms it is running.
The default data directory is `Path.home() / ".WinLauncher"`. Startup copies existing
settings and catalog/history/favorites from the former LocalAppData directory
without removing the originals or replacing existing new files. SQLite's backup
API includes WAL data; a legacy instance lock prevents copying during an active
session. Old Startup shortcuts naming the former default are redirected to the
new directory. Other explicit `--data-dir` paths remain isolated.

Only the instance-lock owner opens `winlauncher.log`. A standard-library
`QueueHandler`/`QueueListener` writes UTF-8 logs outside the GUI/keyboard threads,
rotating at 5 MB and keeping five backups. Startup, search engine/timing,
shortcut dispatch delay, settings changes, focus transitions and unhandled
exceptions are recorded. While the bar is visible, the controller also logs
event-loop gaps over 250 ms. During such a gap,
`ui/stall_tracer.py`, a watchdog thread fed by the same 100 ms heartbeat, logs the
GUI thread's Python stack once to help identify the cause. Hiding the bar
stops the heartbeat and puts the watchdog to sleep until the next show.
Focus logs identify the foreground executable/PID/class without window titles
or query text.

Plugins and native libraries share the process, so a fault in native code ends it
without an exception. `CrashRecorder` keeps `crash.log` open for `faulthandler`, which
writes the faulting thread's stack from inside the fault. Only that one: dumping the
other, still running threads read changing frames and could crash the process
itself. Windows also reports exceptions that are handled later, so a clean exit deletes the file; a report at the next start means
the previous run never exited cleanly, and goes into `winlauncher.log`.

At startup `truststore` makes Python's `ssl` verify servers with Windows'
certificate verification, for WinLauncher and every plugin: Python alone misses root
certificates a company distributes by group policy, so HTTPS through an inspecting
company proxy failed. Qt's own requests already use Schannel.

Python's cycle collector runs on whichever thread allocates when a threshold is
reached. Freeing a Qt wrapper caught in a reference cycle on a worker destroys its
widget or timer off the GUI thread and crashes the process later, at a random
spot. `ui/garbage.py` therefore switches automatic collection off at startup and
collects on a 500 ms GUI-thread timer with Python's own thresholds. The UI flow
tests install it too and collect after every test: before, a controller left
behind by one test was freed on the stall tracer's thread at random and ended
CI runs without a traceback.

Shell icon queries run on one daemon worker and return `QImage`s through a queued
Qt signal; only the GUI thread creates pixmaps. Painting uses a generic icon until
the cached shell icon arrives, so a slow shell extension cannot block input or
shutdown. An item's own icon is read only when its drive answers and the file is
no cloud placeholder (`storage.is_online_only`); otherwise the icon for its
extension is used, so showing an online-only OneDrive program never downloads it.
The file preview follows the same rules: `PreviewPane` asks for the selected item
once the selection rests, `ResultActions` runs `load_preview` on the single
`PREVIEW` worker, and the pane drops anything that arrives for an earlier item.
A plugin item becomes a `PluginPreviewRequest` instead: `load_plugin_preview`
runs on the `PLUGIN_PREVIEW` pool (two workers; a live plugin's search runs
likewise on the `LIVE_SEARCH` pool), calls `PluginHost.preview`
without the plugin's lock, as answers do, and reads a file or picture the plugin
names with the same bounded loaders. The pane sets the request's cancel event when
the selection moves on and compares plugin hits by plugin and item, not score.
Workers return `QImage`s and strings only; the pane makes the pixmap and lays out
the text. Pygments is imported on the worker at the first colored file, and the
colors follow the theme the `PreviewRequest` names. The process loads QtPdf before
the Qt application starts: the loader's DLL search would otherwise keep Qt's PDF
image plugin from finding `Qt6Pdf.dll`. The pane is created on
first use, so a launcher without the setting builds no preview widgets. Hiding the launcher cancels pending and active searches. Windows focus
requests are verified; a denied request gets one attempt with the foreground input
queue temporarily attached, always detached in `finally`. A later focus change is
logged without repeatedly pulling focus away from another application.

The updater's post-fetch revision count also runs through QProcess, keeping
periodic Git work off the GUI thread. `GCM_INTERACTIVE=Never` and
`GIT_TERMINAL_PROMPT=0` prevent background credential dialogs/prompts.
Both manual and periodic checks continue when a release is already known;
`ReleaseUpdater` emits availability changes only when the offered version changes,
so repeated checks do not repeat tray notifications. The controller waits for a
manual check before offering the update, and cancelling the dialog leaves the
offer intact.

## Operational choices

- The catalog stores local metadata. Explicit `contains:` searches read eligible
  files on demand in Rust. Previews also read the selected file on demand.
  Plugins, website searches and update checks may contact external services.
- Explicit roots rather than an automatic administrative whole-volume scan.
- SQLite rather than another database dependency.
- Qt Widgets via PySide6; Windows integration via ctypes and pywin32.
- No elevation, shell extension, service or scheduled task. Autostart is an
  ordinary per-user Startup shortcut created only on request, using the shared
  `IShellLink` adapter without Windows Script Host.
- Original Python implementation and artwork.
