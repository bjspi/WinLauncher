# Behavioral specification

## Catalog

The catalog records absolute path, normalized name/path, item kind, size,
modification time and Windows attribute bits. Executables and `.lnk`, `.url` and
`.appref-ms` files are applications; other ordinary files are files. Directory
entries are folders. Application display names omit their extension.

Configured roots are recursive unless they have a depth (`folder_depths`, 1–30
levels, chosen beside the folder list): then entries up to that many levels below
the root are listed, folders on the last level without their contents, and file
changes and folder rescans deeper down list nothing. A root inside another root is
dropped when the outer one reaches as deep; otherwise both stay, the outer scan
stops at the inner root and the inner one lists its own tree, as for a theme folder
listed in full inside `D:\Projects` limited to 3 levels. With
`code_projects_top_level` (off by default) a folder holding a project marker
(`.git`, `pyproject.toml`, `setup.py`, `package.json`, `composer.json`, `Cargo.toml`,
`go.mod`, `pom.xml`, `build.gradle[.kts]`, `settings.gradle[.kts]`, `*.sln`) lists its
own entries but not the contents of its subfolders, also for file changes and
rescans below it; a root that is a project is listed in full. Every scan marks such
folders with attribute bit 2^40, and `rank_code_projects` adds a normal-class priority
rule (+45) for that bit, which both search engines apply. It is not a high rule, so
projects stay in the normal band and a better match, such as an exact name, still
ranks above a project whose path merely contains the query. The Search folders page shows
how many entries each root lists and, for a chosen depth, how many of them would go;
**Analyze…** (`catalog/analysis.py`) suggests a depth for roots listed in full from
2,000 entries, as deep as the deepest entry ever opened (3 to 6 levels) when it
leaves out at least 30 %, the projects switch when projects' subfolders hold 1,000
entries or more, and a low rank (-20) for up to five of the largest folders from
1,000 entries of which nothing was opened, each with the entries it touches and the
opened ones among them; ticked suggestions fill in the dialog's fields. Each root
folder is itself an entry, so `D:\Projects` is found by name; drive roots have no name and are not listed, and an Explorer
folder outside every root only lends its scope. Typing in such a folder lists its direct
entries live and scans its subfolders for deeper matches until the next full scan drops
them. After visiting 20,000 entries (including exclusions) the scan publishes
what it found and keeps the rows of nested search folders. On a share or mapped network
drive it is not scanned at all unless **Subfolders on network drives** under
Settings → Explorer & dialogs (`explorer_scan_network`, default false) is on; search
folders on the network are scanned as always. With application discovery enabled, Start menu
directories are scanned for launchable entries and HKCU/HKLM App Paths are read in
both registry views. Store apps, which have neither, are taken from Windows' "All apps"
list (`shell:AppsFolder`, entries whose AppUserModelID names a package): before each
full scan WinLauncher keeps one shortcut per Store app in
`%LOCALAPPDATA%\WinLauncher\Store apps` and indexes that folder like a Start menu
folder. Shortcuts show the icon they name or their target's, without the shortcut
arrow.

With Windows tools and settings enabled (the default), each full scan keeps
shortcuts in `%LOCALAPPDATA%\WinLauncher\Windows settings`, indexed the same way,
one subfolder per kind. All names come from Windows in the display language, so
nothing is translated by WinLauncher:

- `Control Panel`: all Control Panel items and the tasks of "All Tasks" (God Mode,
  `shell:::{ED7BA470-8E54-465E-825C-99712043E01C}`), as shortcuts to their shell
  items, with their own icons.
- `Settings`: the entries of the Settings app's search index
  (`%WINDIR%\ImmersiveControlPanel\Settings\AllSystemSettings_*.xml`), titled with
  their resolved description and opening their page with `explorer.exe ms-settings:…`.
  The page-to-link table is read from `SystemSettings.dll`, where each page id
  precedes its `ms-settings:` link. Entries whose page has no link, and titles longer
  than 90 characters, are left out.
- `Tools`: the management consoles in `System32\*.msc`, titled from the console in
  the display language (`System32\<language>\*.msc`), and a fixed list of system
  programs titled with their file description. Both keep their file name in the
  title, as in *Dienste (services.msc)* or *Task-Manager (taskmgr)*.
- `Shell folders`: one shortcut per virtual known folder that Windows can name,
  titled with its display name and its `shell:` name, as in *Papierkorb
  (RecycleBinFolder)*. Ordinary searches find them by either name, and `shell:`
  navigation opens them through these shortcuts.

*Settings detail* chooses between every setting (the default) and pages only.
Pages only keeps the Control Panel items without the God Mode tasks, and only the
search-index entries Windows names after their page (`AAA_<page id>`, variants
`AAA_<page id>-<n>`), such as *Standard-Apps* or *Soundeinstellungen*.

The option *Also in English* repeats this below `English` with the thread's display
language set to `en-US`, leaving out names the display language already has. It
can be enabled only for a Windows shown in another language; turning it off
removes the `English` folder.

An explicitly selected root may be a symbolic link or directory junction. Links,
junctions and offline directories encountered below that root are skipped. Metadata
for ordinary files, including some cloud placeholders, can be
indexed without reading contents. Access failures appear in the scan report and
preserve entries under the failed path; readable siblings still reconcile deletions.
A wholly unavailable root retains its snapshot. A missing item may therefore remain searchable until a
successful refresh; attempting to open it reports an error and does not learn a
launch.

Network shares and mapped drives may stop answering: a dead server, a sleeping
NAS or a share behind a disconnected VPN blocks Windows' first call for about 20
seconds. WinLauncher waits at most 2 seconds for a drive or share root, and while
that root's check is still hanging, it does not wait again. Opening, revealing,
Open with, menu commands and Windows' own context menu then report "`\\server\share\`
does not respond", or "is not connected" for a missing drive. Search results
from such a drive are not marked as deleted. The bar never freezes for them.
Cloud placeholders (OneDrive and other "files on demand") are never read for
their icon or content search; such files show the icon of their extension.
Opening one downloads it as Explorer would.

Scans publish atomically. Cancellation must leave the previous catalog unchanged.
A changed subtree refresh must preserve unrelated entries. On startup, a refresh
is requested; file metadata notifications trigger exact-file refreshes, structural
changes trigger subtree refreshes, and the default periodic full
refresh interval is 1,800 seconds; it only repairs events the folder watcher missed. The interval is configurable from 30 to 86,400
seconds after the previous full scan completes. Requests queue behind running scans;
partial repairs cannot postpone the periodic full-scan deadline.

Startup, periodic and manually requested full scans ask Windows to lower the scan
thread's CPU and disk I/O priority. While walking folders and checking registered
applications, a full scan targets about 60% of one logical processor. Short,
cancellable pauses account for time already spent waiting for I/O. This is an
average target during traversal. Preparation and atomic publication can briefly
use more CPU. Searches, folder repairs and exact-file updates keep their usual
priority and have no such pauses.

Only full scans show an activity line in the bar. While walking the search folders
and checking registered applications, the counter updates about every 200 ms as
entries are visited. It includes excluded entries, even if an entire listing is
skipped by name. Index status reports indexed and skipped entries separately.
The watcher's exact-file and subtree refreshes run silently, so a busy folder
does not make the open bar jump. A search running while the catalog changes
finishes first and then runs once more. The index status dialog describes the last
completed full scan, not these refreshes.
Directory metadata-only notifications wait for periodic refresh; they do not trigger
recursive scans of their parents. A scoped scan containing separate configured
sources retains their snapshots and indexing modes, even when a depth limit,
a project boundary or the visit budget prevents traversal. Repairs queued for
a nested source remain pending when its parent is repaired. Hiding an Explorer search
inside an existing source does not request an additional full scan. When a failed
folder watch works again, its whole root is repaired, because changes during the
outage were not reported. A watch failure is reported once per outage, with the
Windows error, and stays visible in the launcher, the tray tooltip and the index
status until the watch is restored.

Paths longer than Windows' 260-character limit are indexed, watched and searched
like others: file-system calls use the extended-length form (`\\?\C:\...`,
`\\?\UNC\server\share\...`) from 240 characters on, while the catalog, the UI
and opened paths keep the ordinary form. This does not depend on the system-wide
long-path setting.

## Exclusions

An explicit directory exclusion applies to itself and every descendant, with path
component boundaries (`cache` does not exclude `cache-copy`). Matching uses absolute,
nonexpanding uppercase path identities. Search text independently uses NFC, full
case folding and no accents (the combining marks of the canonical decomposition). Alternate Windows casing retains favorites and usage; Unicode names
that merely share search normalization remain separate identities. Case-sensitive
NTFS directory namespaces are not supported.

Patterns without a separator match file and directory names; `*`, `?` and bracket patterns
use Python fnmatch semantics. Patterns with `/` or `\` match folder paths; both
separators are equivalent and matching is case-insensitive. In them `*`, `?` and
`[…]` stay within one folder name, while a `**` segment spans any number of
folders (including none). A pattern starting with a drive (`D:/Tools/*`) or a
separator (`\\server\share\*`) matches from the root; any other path pattern
matches the trailing folders of a path, so `Projects\Android\*\build` excludes
`D:\Work\Projects\Android\App\build` and `Android/**/build` excludes every `build`
folder at any depth below an `Android` folder. Matching directories exclude their subtree.
For example, `*.lnk` excludes Windows shortcuts by default. Name patterns without
a separator do not apply to entries from application sources (Start-menu folders and
registered App Paths), so installed applications stay searchable; folder exclusions,
path patterns and markers still apply to them. Filename/extension
priority rules with `search_priority: "ignored"` can also exclude files by name or type.

A configured marker name found in any ancestor directory excludes that directory
and its descendants, including when the ancestor is above a scan root. A marker
is detected by existence; WinLauncher does not modify it. Defaults are `.nobackup`,
`.no-backup`, `pyvenv.cfg` (Python virtual environments) and `conda-meta` (Conda
environments); a marker may be a file or a directory. Default folder-name patterns
exclude version-control metadata (`.git*` also covers copies such as `.git_old`,
and `.github`), Python/JavaScript caches and environments,
build output (`build`, `dist`, Gradle/Android/CMake folders), IDE state and Windows
system folders; the README lists them. Excluded paths never gain eligibility from a favorite, history
or priority boost. Search rechecks current exclusions rather than trusting only
the last scan. If marker metadata cannot be checked, search hides the affected path
and indexing preserves its old snapshot while reporting the error. Marker creation triggers subtree cleanup where a watcher is active;
marker removal allows reindexing. Roots excluded when monitoring starts rely on the
periodic refresh to rediscover removal of their marker. With
`keep_marked_folders` (off by default; **Settings → Exclusions → Keep marked folders
findable**) a marked folder stays an entry of its parent and is found by name, while
everything inside it stays excluded as before.

**Folders the user names are read live, excluded or not.** Exclusions decide what the
catalog holds and what searches everywhere find; they never hide the one folder the user
asks for. A typed path (`D:\Temp\project\`), the scope chip and an Explorer window
therefore show the same direct entries of a folder, even if it or a folder above it is
excluded by path, pattern or marker. In such a listing every subfolder shows, as in
Explorer; a file is left out only if a rule names it itself, such as `*.lnk` or its own
excluded path (`ExclusionPolicy.allows_listed`). Ignored and low priorities apply as
everywhere. `in:` stays a filter over the catalog, with its learned order and priority
classes, so in an indexed folder it finds what the catalog holds; if the folder is
excluded or the catalog holds nothing below it, `in:` reads it live like the others.
The scope chip of an excluded folder is amber and reads `in project · excluded`; its
tooltip gives the reason.

For subfolders the catalog cannot answer (`search/folder_only.py`), a typed path and the
Explorer bar leave them out, while the launcher's chip and `in:` read them on demand (see
below). Where they are left out, the bar says so:

- the launcher's footer reads "this folder only", or "this folder only (excluded)",
  instead of the number of indexed entries, with the reason as its tooltip; the Explorer
  bar's narrow footer does so only if its chip names another folder;
- without a match, the message names the folder and the reason: "No matches directly in
  project. The folder is excluded, so its subfolders are not searched."

The same footer and message appear for every typed path that lists or completes a
folder, since direct navigation never searches subfolders; where the catalog holds
entries below the folder, the explanation points to `in:`. A folder that cannot be listed
(access denied) and a drive that is not connected or does not answer are reported as
errors, never as "no matches"; `in:` still finds the catalog entries of a disconnected
drive.

**On-demand search.** When the launcher searches with the chip or `in:` in a folder that
is excluded, or below which the catalog holds nothing, it reads the subfolders once in
the background (`search/on_demand.py`), the nearest levels first. The direct entries show
at once; the query runs again as more is found, resting three times as long as the last
pass took, and once more at the end. While better matches arrive, the first row stays
selected until the user selects another. Enter before anything was found opens the first
hit that arrives, unless the text changes or the bar closes first. The folder is read
again when the bar opens anew or the search comes back to it; later changes in the
subfolders are not seen until then. Nothing enters the catalog: a result
that has vanished meanwhile is reported without rescanning its folder.

- What excludes the folder itself or one above it does not count, since the user asked
  for it. Below it the catalog's rules apply: excluded names and paths, the contents of
  marked folders, ignored priorities, links and offline folders are left out. A marked
  folder itself shows even without `keep_marked_folders`, as in every live listing, so
  Tab can go on inside it.
- It ends after 200,000 entries, excluded ones included, or 15 seconds, or the limits
  set under Settings → Search folders → On-demand search: **Stop after entries**
  (`on_demand_max_entries`, 10,000–1,000,000) and **Stop after seconds**
  (`on_demand_max_seconds`, 5–120). 100,000 entries take 50 to 100 MB of memory and
  lengthen each search by about 0.2 s. The time is
  checked between entries, so a drive that hangs can hold it longer; nothing else waits
  for it.
- Subfolders on network drives are read only with **Subfolders on network drives** on
  (`explorer_scan_network`); otherwise the folder alone is searched, as described above.
- An amber note in the footer replaces the search time: "Slow on-demand search · 23,000
  scanned…", then "On-demand search · 68,464 scanned", or "stopped at 200,000" and
  "stopped at 187,654 (15 s)" at a limit. Its tooltip gives the reason and, at a limit,
  the way on: Tab into a subfolder.
- Without a match the bar says "Nothing found in project or its subfolders yet. Still
  searching…" until the reading ends, and offers "Search inside files" only then.
- `contains:` reads files, so it does not run again before the reading ends.
- Without text or a filter the chip lists only the folder's own entries, as its typed
  path does. `in:` alone lists the subfolders' entries too, like in an indexed folder.
- **Search excluded folders on demand** (`on_demand_search`, on by default) turns it off;
  then the folder alone is searched, as described above.
- **Keep results in memory** (`on_demand_keep`, on by default) keeps finished readings
  after the bar closed; without it they are dropped then. The next search in the folder
  shows them at once, with "On-demand search · 67,042 kept, updating…" in the footer,
  while the folder is read again; the new reading then replaces them. One that is cut
  short by closing the bar changes nothing. `contains:` waits for the new reading, so it
  opens no file in a folder excluded meanwhile. All kept folders together hold at most as
  many entries as one search may read; the oldest go first. Changed settings and quitting
  WinLauncher drop them all; nothing is written to disk.
- The search is offered to the launcher alone: an Explorer or file dialog bar that takes
  over the window drops what was read.

## Query language

The text `?` alone, or `?` followed by a space and words, asks for the syntax
instead of searching (`search/syntax_help.py`): the results are the filters with
an example and their meaning, then the user's website keywords and the keywords of
enabled plugins, then the rows enabled plugins add (`Plugin.tips`, meanings prefixed
with the plugin's label; choosing one types its insert, else its example), only those
containing every typed word, ignoring case. Choosing
one replaces the query with the filter, such as `date:`, and keeps the bar open;
Ctrl+C copies it. `?eport` and other text that merely starts with `?` stays a
wildcard search.

Queries are limited to 512 characters, terms to 128 characters; control characters
and invalid operator values are rejected with a message naming the operator and its
accepted values. Double-quoted tokens preserve spaces; an empty quoted token (`""`)
is ignored; apostrophes are literal characters. A search term written with double
quotes is exact: it matches only as contiguous text, never by initials or as a fuzzy
subsequence; quoted filter values and exclusions are unaffected. Repeated `ext:`,
`path:` and folder filters accumulate; size bounds intersect, and so do all date
bounds (`date:`, `after:`, `before:`); for other filters the last value wins.
Unsupported dates return a validation error. Windows backslashes remain literal.
Matching is NFC-normalized, case-insensitive and accent-insensitive in both directions:
`lohn` and `löhn` both find `Lohn` and `Löhne`. A term the path contains only with other
accents than typed ranks lower: by 5 points when the path has accents the term lacks
(`lohn` lists `Lohn` before `Löhne`), and by 45, about one kind of match, when typed
accents are missing (`löhn` lists `Löhne` before `Lohn`). Fuzzy matches, folder parts,
extensions and exclusions ignore accents.

| Expression | Contract |
| --- | --- |
| `annual report` | Every term must match the name or literal full path; one- and two-character terms match the name only |
| `"annual report"` | One exact term containing a space: contiguous text only, no initials or fuzzy subsequence |
| `*.json`, `report?.json`, `report[0-9].json` | Whole-filename fnmatch patterns, including the extension |
| `type:file`, `type:folder`, `type:dir`, `type:app` | Restrict item kind; overrides the UI kind button. `t:` is shorthand for `type:` |
| `ext:pdf,txt`, `ext:pdf;txt`, `ext:(jpg,png)`, `ext:doc*` | Any listed extension/fnmatch pattern, case-insensitive, optional leading dots and list parentheses; `,` and `;` separate |
| `in:"D:\Work Projects"` | Restrict to descendants of this absolute folder; read live and on demand if it is excluded or the catalog holds nothing below it (see Exclusions) |
| `report D:\Work\`, `"D:\Work Projects\" report` | An absolute folder token ending with a separator acts as `in:` within a search; a leading unquoted absolute path navigates directly |
| `path:projects/reports` | Match parent folder components in that order; intervening components allowed |
| `reports\ 2024`, `work\client\ proposal` | A relative token ending with `\` or `/` acts as `path:` |
| `python/codex-lb`, `work\client\proposal` | An unquoted relative token with inner separators splits into `path:` parts and a name term, like `python/ codex-lb`; quoted tokens, wildcards and `.`/`..` parts stay text |
| `name:annual` | Match the stem only, excluding the extension and parent path |
| `!archive`, `-archive`, `-"old version"` | Reject a literal substring anywhere in the full path |
| `!ext:tmp,bak`, `-ext:(tmp;bak)`, `!*.bak` | Reject these extensions/fnmatch patterns; `*.ext` only when `ext` has no wildcard, dot or separator |
| `match:keyword` | Exact/prefix/word-prefix/substring matching; no fuzzy subsequences or initials |
| `match:fuzzy` | Also permit initials and ordered, noncontiguous name characters (default) |
| `score:combined` | Text relevance plus personalization and configured boosts (default) |
| `score:match` | Text relevance only; eligibility and low fallback still apply |
| `sort:score` | Search class band then descending relevance (default) |
| `sort:name` | Ordinary before low results, then alphabetical name |
| `sort:modified` | Ordinary before low results, then newest modification |
| `after:2025-06-01` | Modification on or after local midnight on this day |
| `before:2025-06-30` | Modification through the end of this local day, inclusive |
| `after:2026-`, `after:2026-02*` | Start of the specified local year/month (January 1 / February 1) |
| `before:2026-`, `before:2026-02*` | Through the last day of the specified local year/month |
| `date:today`, `date:yesterday` | Since local midnight today; yesterday's whole local day |
| `date:week`, `date:month`, `date:year` | Since local midnight on the first of the last 7, 30 or 365 calendar days, today included |
| `date:2026`, `date:2026-07`, `date:2026-07-15` | That whole local year, month or day |
| `date:2026-01..2026-06` | From the start of the first period through the end of the last, inclusive |
| `date:>2026-07`, `date:>=2026-07` | After the end of the period; from its start |
| `date:<2026-07`, `date:<=2026-07` | Before the start of the period; through its end |
| `size:>5kb`, `size:<2mb` | Strict file/application size comparison; `>=` and `<=` include the boundary |
| `size:10mb..1gb` | Inclusive file/application size range |
| `contains:"invoice number"`, `contains:gsk_*` | Case-insensitive text/fnmatch content filter; needs the Rust engine |
| `content:text`, `rg:text` | Aliases for `contains:`, including its fnmatch semantics |
| `low:true` | Include low results even when ordinary/high results exist |

An Explorer session supplies the default folder scope. An explicit `in:` or an
absolute folder token ending with a separator within a search overrides it; such a token expands
variables like `in:`. The scope directory itself is excluded from its descendant
results. Folder-path matching uses the selected keyword/fuzzy matcher on each
parent component. Unknown prefixes remain literal text, which allows ordinary
paths containing colons within a search (`report C:\Work`). A leading unquoted
absolute path instead enters direct navigation. A token of separators alone is a term.

A token starting with `!` or `-` and longer than that character is an exclusion,
including quoted text (`-"old version"`). A lone `!` or `-`, and a dash inside a
word (`my-file`), is ordinary search text. `!ext:`/`-ext:` accept the same lists and
patterns as `ext:` and reject candidates of any kind whose extension matches;
exclusion wins over an including `ext:`. Other exclusions, including `!*.tar.gz`,
`!*.b?k` and `!type:file`, remain literal path substrings.

Size units use powers of 1024, case-insensitively: bytes (`b`, `byte`, `bytes`),
`kb`/`kbyte`/`kbytes`/`KiB`, and equivalent `m`, `g` and `t` prefixes. No unit means
bytes. Decimal points and commas are accepted; byte bounds are rounded exactly
according to the comparison. Spaces after `size:` or its comparison are allowed.
A range `a..b` rounds its start up and its end down to whole bytes, and both ends
need an amount; `size:1gb` without a comparison or range is an error. Repeated
comparisons and ranges form an intersection; invalid units, out-of-range byte bounds
and empty ranges report validation errors. Folders are excluded by size filters;
no recursive folder-size calculation is performed. SQL, Python and native ranking
apply the same inclusive integer byte bounds. An extension with a different API
version is not used, so newly added filters cannot be silently ignored.

Dates accept `YYYY`, `YYYY-MM` or `YYYY-MM-DD`, with an optional trailing `*` or
`-`. Missing parts expand to the first day for `after:` and the last day for
`before:`; leap years and local midnight boundaries are respected. Any other day
that Python's `date.fromisoformat` accepts is also valid, such as the compact
`20260215` and ISO week dates like `2026-W07` (its Monday) or `2026-W07-3`.
`date:` periods, ranges and comparisons use the same forms; any single ISO day is a
one-day period. Relative names (`today`, `yesterday`, `week`, `month`, `year`) are
case-insensitive, belong to `date:` only and are resolved against the local date
when the query is parsed; they cannot be combined with `..` or a comparison.
Relative values except `yesterday` have no upper bound. A range ending before it
starts, or intersecting date filters without a common day, is an empty-range error.

Fnmatch patterns support `*`, `?`, character sets/ranges and `[!...]` negation;
`[[]` escapes an opening bracket and an unmatched `[` is literal. `*` has no
special recursive meaning. Quoting preserves patterns. Matching uses the same
normalization as ordinary terms, with either slash spelling accepted in paths.
Without a separator, patterns match only the display name or actual filename,
never a parent folder. `name:` matches the stem; `path:` matches ordered parent
components. Patterns are not fuzzy, but accompanying ordinary terms may be.
The Python engine uses standard-library fnmatch; Rust uses its own translator
(`native/src/glob.rs`), which mirrors CPython's `fnmatch.translate`, with regexes
compiled once per query. SQL only supplies a safe candidate superset: excluded
extension patterns are left to the engines, and exact terms use substring rather
than subsequence patterns in the fuzzy pass. Excluded terms remain literal
substrings.

Rows show approximate catalog size when a size filter is active and the local
modification timestamp when a date filter is active, including in Explorer mode
and accessible text. Painting performs no filesystem metadata reads. Creation
timestamps are not stored or used by the modification date filters.

Content search uses ripgrep's `grep-regex` and `grep-searcher` crates, with one
fnmatch matcher compiled per query and a reusable streaming buffer per worker. It applies
after ordinary ranking and exclusion checks, before a candidate enters the result
heap. Candidates beyond the result limit remain eligible, so an early set of
content mismatches cannot hide later matches. Contents are read afresh without a
content index. Only allowlisted text/source/configuration extensions and common
extensionless text names are eligible. Files must be regular, locally available
and at most 64 MiB according to current filesystem metadata. BOM-marked UTF-16 is
decoded automatically; NUL detection skips binary input. Office/PDF/media and
executables are not parsed. Unreadable, deleted or unsupported files do not match.
Read chunks check cancellation, and scanning runs with the Python GIL released.
`content_search_threads` selects 1–16 parallel file scans (default 4), exposed in
the Search folders settings page. It changes no catalog membership and needs no rescan.
Only candidates that pass ranking and exclusions enter a bounded queue (at most
twice the worker count in flight). Results enter the heap in candidate order,
preserving ranking, ties and result limits. Workers are joined when the search
finishes or is cancelled; ordinary filename searches start no content workers.
Each worker uses the ripgrep crates directly, without launching a process.
Increasing parallelism can increase disk activity and buffer memory use.
`contains:` requires nonblank text of at most 128 characters. Fnmatch patterns
(`*`, `?`, `[0-9]`, `[!0-9]`) match substrings within individual lines, without
spanning line boundaries. Regex punctuation remains literal; `[*]`, `[?]` and
`[[]` escape wildcard characters. Repeated filters keep the last value. Python mode
or an incompatible extension reports a clear error; it never silently drops the
content constraint.

`contains:`, `content:` and `rg:` share validation, matching and the canonical
`contains:` history key. Mixed repeated aliases keep the last value. They all use
fnmatch syntax, with identical behavior for regex punctuation.

Extension lists are OR alternatives, also across repeated `ext:` filters.
Optional parentheses may contain spaces, for example `ext:(jpg, png)`. Each
extension/pattern is normalized without its leading dot and matched in full;
`ext:doc*` includes `doc`, `docx` and `docm`, while `ext:doc,docx` includes only the
two named extensions. SQL narrows wildcard candidates conservatively, and both
engines apply the complete fnmatch pattern before retaining a result.

The footer exposes Files, Folders and Apps toggles, also reachable with Alt+1,
Alt+2 and Alt+3, as line icons in the theme's color. Clicking the active toggle again or using Alt+0 restores All.
Typed kind filters update toggle/menu state. Selecting a toggle removes typed
`type:`/`t:` overrides while preserving other query tokens and quoted values.

Leading absolute paths (drive paths and UNC shares), `%VARIABLE%`, `shell:` (in
any case) and `~`/`~/`/`~\` enter direct path navigation, even outside indexed
roots. The whole trimmed input is one path, including spaces and any text that
would otherwise be a filter; no quotes are required. One pair of quotes enclosing
an absolute path, as Explorer's "Copy as path" produces, is removed. A `file:`
URI (`file:///D:/My%20Files/`, `file://server/share/`, also `file://localhost/…`
and `C|`) navigates to its decoded drive or UNC path. A drive letter without its
colon followed by a separator (`D/Projects/x`, `d\Work`), as some tools print
paths, navigates like `D:/Projects/x` when Windows has that drive at the moment
(asked without touching the drive); otherwise it stays a folder search such as
`a/b`. For a
catalog search
with terms and filters, use `in:"D:\Work" report` instead of `D:\Work\ report`.
Drive-relative paths (`C:Work`), root-relative paths (`\Work`), incomplete UNC
server names and Win32 device paths (`\\.\…`, `\\?\…`) do not enter direct
navigation.
An exact existing path returns the file/folder without enumerating its parent;
a trailing separator shows the folder itself first ("Direct path", whatever its
name and priority band), then its direct children, ordered as in the scope chip, and an incomplete last component
completes names by prefix. A pasted file path can be opened directly or revealed
with Show in containing folder / Ctrl+Enter, without a catalog entry. `%` and an
incomplete name suggest every `%NAME%` that starts with the typed text and names an
existing folder: environment variables whose value is a folder (so values such as
tokens never appear) and Windows known folders without a variable. These are a
curated list of familiar names first (`%DESKTOP%`, `%DOCUMENTS%`, `%DOWNLOADS%`,
`%STARTUP%`, `%SENDTO%`, `%FONTS%`, `%SAVEDGAMES%` and others), then every known
folder registered under
`HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\FolderDescriptions`, named
without its spaces (`Common Desktop` as `%COMMONDESKTOP%`). The platform layer
resolves known folders through Windows, so redirected folders are followed; names
reaching the same folder appear once, environment variables (by name) first, then
the curated names, so `%DOCUMENTS%` is shown rather than the registry's
`%PERSONAL%`; every name still resolves when typed in full.

`shell:` and an incomplete name suggest Explorer's shell folders, the registered
known folders under the names the Run dialog and the Explorer address bar take,
such as `shell:Startup` or `shell:Common Start Menu`. Names compare in any case
and keep their registered spelling in the title. Folders on disk are suggested if
they exist; virtual ones (Recycle Bin, Network Connections, Printers and so on)
have no path and open through the shortcuts kept in `Shell folders` (see Windows
tools), so they need Windows tools enabled and a full scan first.
`shell:Name\` and `shell:Name\rest` browse and complete like paths; an unknown name reports "Unknown shell folder". If Windows
cannot list its known folders, navigation keeps working with environment
variables and paths only.

Suggestions and exact `%NAME%` references show the alias (uppercase for
variables) as their title and the full resolved target as their location,
tooltip and accessible description. Within their priority band, suggestions are
ranked like other results: favorites first, then the most recently opened, then
by alias. Known folders are resolved without checking that they exist, so one
redirected to a server that does not answer cannot block; navigation checks the
target through its drive probe. A trailing separator or subpath restores
normal file/folder names. Actions and favorites always use the real target path,
never the displayed alias. Their explanation reads "Windows folder variable" or
"Windows shell folder"; other exact targets read "Direct path" and listed or
completed entries "Path completion". Exclusions never hide what the user typed: an
exact path, a named target (suggestions and exact `%NAME%` references, including a
shell folder's shortcut) and names completed from their start. A folder listed with a
trailing separator follows the rule for folders the user names (see Exclusions).
Unknown completed names and relative expansion values report an error, and so
does a folder that cannot be read (for example, access denied). Entries that
vanish or deny access during listing and dangling links are left out.
Resolution and enumeration run on a dedicated navigation worker pool, obey
type and priority rules, support cancellation and the result limit,
and do not recursively scan or add entries to the catalog. Before reading, the drive or share root is checked on a separate
thread for at most two seconds; a root that does not answer reports an error,
and folder variables on
such a root are not suggested. Catalog searches never wait for navigation.
`in:` also expands environment/home variables.

## Search classes and boosts

Folder, filename regex, extension and Windows attribute rules produce a search class
and a numeric boost independently. Filename regex rules specify whether they apply
to files/applications, folders, or both. Attribute masks match when all bits in the
mask are present. Hidden = `2`, system = `4`, offline = `4096` are examples.

Among folder rules only the most specific matching path contributes. All matching
nonfolder rules contribute. Their numeric weights are summed. Every individual
weight must be an integer from -100 to 100.

Class combination is deterministic:

1. Any `ignored` rule makes the item ineligible.
2. Otherwise, any `low` rule makes it a low-priority fallback.
3. Otherwise, any `high` rule puts it in the high class.
4. Otherwise, it is normal.

Ignored folders are pruned during traversal. Existing rows affected by a newly
ignored folder-name rule are fully removed on refresh; filename rules are not
inherited by unrelated descendant filenames during search. Use an explicit excluded
path or folder priority when immediate subtree suppression is required.

In combined score order, high results precede normal results regardless of numeric
score; low results follow both. With the default `low:false`, low results appear
only when there are no normal/high matches across the entire search, including
both live and catalog results in Explorer. In text-only mode high and normal share
one band; explicit alphabetical/date order also ignores their distinction. The
configured display limit, 10–200 (default 60), is applied after candidate ranking.

## Independent relevance formula

These weights are WinLauncher's own, chosen and tested independently.
For each positive term, the first matching rule supplies its text score:

| Match | Score |
| --- | --- |
| Exact name or stem | 150 |
| Name prefix | 110 |
| Word prefix | 90 |
| Name substring | `75 - 0.05 × starting offset` |
| Initials / camel-case abbreviation | 65 |
| Literal full-path substring (terms of three or more characters) | 35 |
| Fuzzy name subsequence | 5–60 |

Plain terms shorter than three characters never match the parent path, in SQL
candidate selection, eligibility and scoring alike: nearly every path contains a
drive letter or some other one- or two-letter fragment, so `d` would otherwise
make the whole catalog a candidate through `D:\`. Wildcard patterns, `path:` and
folder filters keep their own rules.

Fuzzy matching requires at least two characters and preserves character order. Its
dynamic program rewards consecutive characters and word/camel-case boundaries,
penalizing gaps and late starts. It runs in O(term length × name length).

Combined scoring adds:

- Applications: 12.
- Favorite: 80.
- Total successful launches: `min(24, 4 × log2(launches + 1))`.
- Successful launches for the query key: `min(35, 7 × log2(query launches + 1))`.
- Recency: `12 / (1 + age in days / 7)` when previously launched.
- Sum of applicable numeric priority weights.
- High search class: 20, in addition to its sorting band.

An empty query with default options shows only favorites and previously launched
items, using these nontext signals; an optional type filter still restricts that
learned set. This start list is computed ahead in a separate prefetch pool while
the bar is hidden (at once after it closes; after catalog or personal changes at
most once per 30 s, since a busy folder changes the catalog every few seconds), so
the bar opens with it at once; a fresh search then confirms it without the typing delay. An explicit constraint such as `ext:pdf` can browse unlearned entries
without positive text. `score:match` removes all those bonuses.
Ties use case-insensitive display name then absolute path. A favorite or explicit
boost can outrank a stronger text match in combined mode. Score explanations are
available in tooltips and expanded view.

Only a successful shell open records a launch. Declining Windows' consent prompt
for a program that needs elevation is neither a launch nor an error. The learning key consists of
normalized positive terms, effective item kind, sorted extension filters and ordered
folder components. Scope, exclusions, score/match mode, size and date filters are
omitted, so related searches share history and a relative `date:today` keeps its key
from day to day. Quoted and unquoted spellings of a term share it too. History clearing preserves favorites. No query
is sent to a remote service.

## Input and actions

Double Ctrl requires two short Ctrl press/release pairs within the configured
interval (default 350 ms, configurable 150–800 ms). Repeats, long holds and Ctrl
chords invalidate the gesture. Ctrl+Alt+Space is an alternate registered hotkey.
The primary instance starts listening after reading its settings, before opening
the catalog and building the window. Shortcuts received during construction are
queued for the first UI event loop turn. They do not wait for plugin loading.

Explorer typing starts only when a recognized file view has focus and a unique
filesystem folder can be resolved. Address bars, search fields, rename fields,
modifier combinations, menus, drag/move operations and injected input pass through. The triggering printable
character is queued to the launcher. Subsequent text is entered into the focused
Qt query field. Virtual shell folders and ambiguous tabs are not intercepted.
After a dead key, the next key is left to Explorer, so accented type-ahead remains
Explorer's. For two seconds after Ctrl+Shift+N, typed keys are left to Explorer
as well: they name the new folder once Explorer opens its name for editing.
IME composition needs target-system validation.

Quick Switch (setting `quick_switch`, on by default) extends Explorer typing to the
common Open and Save dialogs: a `#32770` dialog that hosts a `SHELLDLL_DefView`
file list. Typing starts only while that file list has the focus, that is after
the user clicked into it. The file-name box (where Open dialogs start), the address
bar, search box and navigation pane keep their keys, so names typed there are left
to the dialog. WinLauncher's own file and folder pickers in Settings work the same:
they are modal only to the Settings window, never to the whole application, because
Qt would otherwise block the search bar's keyboard input while they are open.
Escape in the dialog's bar returns the typed text to the file-name box with the
caret at its end, so a name or path meant for the dialog is not lost. `Shell.Application` does not list dialogs, so the folder is read from the
dialog's breadcrumb toolbar, whose text is a localized label followed by the path
(`Address: C:\…`, `Adresse: C:\…`). The path is recognized by its drive letter or
UNC prefix and must be an existing directory. Places without a path, such as
Desktop, This PC or Libraries, still open the bar, because it searches everywhere;
navigating from them works the same way. The same compact bar opens, docked to the dialog, without
arrow-key selection in the dialog. Unlike Explorer typing it searches the whole
catalog rather than the dialog's folder, so any folder, such as the desktop, is a
few keys away. Choosing a folder enters its path into the
dialog's file-name box (control 1148 in Open dialogs, otherwise the first visible
edit outside the address bar and file list), sends the default button's command as
Enter would, waits up to three seconds for the address bar to show the folder and
then restores the file name the user had typed. Choosing a file does the same for
its folder and then enters the file's name and focuses the box without confirming.
Ctrl+G with a file dialog in front, and no other modifier, navigates the dialog to
the current folder of the most recently focused Explorer tab, keeping the typed
file name; it is swallowed only then and passes through everywhere else, also when
that tab shows a virtual folder or has closed. Only window messages that Windows
marshals between processes are used; nothing is injected into the dialog's process.

Open uses the Windows file association or shortcut; reveal selects the result in
Explorer. Applications receive their containing directory as the working directory.
Clipboard actions copy path, filename or parent path. Enter during an outstanding
query waits for matching results rather than opening an older result; a new query
selects its top result. These actions accept
filesystem entries rather than shell commands; WinLauncher does not implement a
command interpreter. Excluding a result's directory asks for confirmation showing
the exact directory, updates settings and refreshes the catalog. Unknown advanced-rule
JSON keys are rejected instead of silently dropping the user's rules.

## Launcher

The launcher is one compact bar: the query field, an optional folder-scope chip and
the application icon, which opens a menu with the type filters (All, Apps, Files,
Folders), Refresh catalog, Expanded view, Center search bar, Settings, About, Restart and Hide. The bar grows with up
to nine results (fourteen in expanded view) and shrinks back to the bare query
field for an empty query without history. Rows show the shell icon (one per file
extension, an application's own, the standard folder icon, and their own icon for
the user's known folders such as Desktop and Downloads), the name with
matched characters highlighted, the containing folder and a `Ctrl+1`…`Ctrl+9`
shortcut that opens that row. Messages (no matches, invalid query, failures),
the result count and persistent problems appear below the results only when
present. The type filter buttons keep their place at the lower right with and
without results. The empty field names what is searched and that `?` lists the
filters. The bar can be dragged by its empty areas.

The launcher bar opens on the cursor's screen, centered and with its top at a
fifth of the screen height. Dragging the shadow beside its left or right edge
changes its width, remembered separately for the compact and the expanded view
(at least 480 pixels, at most the screen). Dragging the bar elsewhere turns off
**Center search bar**: from then on it opens at the same relative spot of
whichever screen it opens on, horizontally relative to the room the bar leaves
free and vertically relative to the screen height, kept on screen. Resizing a
centered bar keeps it centered. **Center search bar** in the bar's menu, the tray
menu and Settings → General shows the same state and applies at once; choosing
it centers the open bar. Widths, position and **Expanded view** are remembered
across starts in `<data>/launcher-bar.json`, apart from the settings; an
unreadable file only loses them. The Explorer bar keeps its fixed width and dock position.

**File preview** (`file_preview`, default false) under Settings → General lets Alt+P
(or F3) open a pane beside the launcher bar's results; the same key closes it. While it
is off, the keys say so in the launcher bar and where to turn it on. The bar widens
by the pane (380 pixels) without changing its remembered width, and the pane is at
least 320 pixels high. Whether the pane was left open is remembered in
`<data>/launcher-bar.json`, and the launcher bar opens the same way, also after a
restart; the Explorer bar has no pane. The pane follows the selection and loads a file once the
selection has rested for 120 ms, on its own worker; a preview arriving for an
earlier selection is dropped. Below the content it shows the name, size and
modification date from the catalog. Content by kind: every image format Qt reads
(PNG, JPEG, GIF, WebP, BMP, ICO, SVG, TIFF …) decoded at the pane's size and turned
upright by its EXIF orientation, unless the file exceeds 64 MB or 100 megapixels;
the first page of a PDF on white paper; for other files the first 64 KB as text
(UTF-8, UTF-16 with a byte order mark, else Windows-1252, with a character cut at
the end left out) unless they contain a NUL byte and are not UTF-16. Of that text, Markdown (`.md`, `.markdown`) is rendered without
the images it links to, and code in a language Pygments knows by the file name
shows its first 300 lines colored for the light or dark theme; everything else
stays plain; for folders a list with the results' icons, folders first
and each group by name, at most 200 of the first 2,000 entries read, and their
count of folders and files beside the date (or "More than 2,000 entries").
Websites, Explorer tools, binary files,
cloud placeholders (never downloaded for a preview) and drives that do not answer
show a note instead.

A plugin item shows what its plugin's `preview` returns: Markdown (rendered
without linked images) or plain text, each cut to its first 65,536 characters; a
local file or folder, previewed like a search result with its size and date read
from the disk; or a picture file without them. The item's title, its modification
date when the plugin gives one, and the plugin's own facts line appear below. By
default an item whose target is an absolute local path previews that file or
folder; other items show "No preview for this item." The plugin is asked once the
selection rests, on a pool of two workers of its own, so a plugin waiting on the
network never delays a file's preview; moving on sets the request's cancel event,
and what arrives for an earlier selection is dropped. The same item ranked anew
while typing keeps its preview. A `PluginError` shows its message in the pane;
another exception or a result that is no `PluginPreview` is logged and shows that
the plugin failed.

When another window takes the focus, the launcher bar closes after a delay set
in Settings: 1.5 seconds by default while the query is empty, 30 seconds once text
is typed, since that search may still be wanted. Both take tenths of a second, a
point or a comma, and 0 keeps the bar open. Coming back before then keeps it open,
and so does focus moving to one of WinLauncher's own menus or dialogs. Settings of
0.22 and earlier with closing switched off load as two delays of 0. The Explorer
bar always closes at once.

A pin button between the settings button and the application icon (or Ctrl+P)
keeps the launcher bar open: opening a result by Enter, click or Ctrl+1…9,
Show in containing folder, the shell menu and custom commands then leave it
visible, and focus leaving it does not start the auto-hide timer. Escape, the
global shortcut in the focused bar and the tray still hide it. The pin lasts until it is turned off
or WinLauncher exits; the Explorer bar has no pin.

The global shortcut and the tray's Search return to a launcher bar that is still
open without the focus, on the cursor's screen: its query, chip and results stay,
with the text selected so typing starts a new search. A closed bar opens empty.

Tab on a selected folder row (including `%NAME%` suggestions and folders found by
direct navigation) makes that folder the scope chip and clears the query; the
footer hint says so for folder rows. A search within the chip works like the
Explorer bar's: live direct entries first, then catalog matches from subfolders,
with locations relative to the folder, so a folder outside the indexed roots or an
excluded one still lists its own entries, the same ones as its typed path, and its
subfolders are searched on demand (see Exclusions). Shift+Tab moves the chip to the parent folder, and
Backspace in the empty field or a click on the chip removes it. On other rows and
without a chip, these keys keep their usual meaning. The Explorer bar's chip is its
Explorer folder: Tab on a folder row searches inside that folder the same way, Tab
on other rows does nothing rather than focus the chip, and Shift+Tab and Backspace
in the empty field go back no further than the Explorer folder (or, in a file
dialog's bar, than searching everywhere); a click on the chip still searches
everywhere.
Every newly shown launcher starts without a chip; returning from Exclude keeps it.

Typing in Explorer opens a smaller one-line variant docked to the bottom right of
that Explorer window, over the date and type columns rather than the names; it
grows upwards and shows each result's subfolder relative to the searched folder.
When the best result is a direct entry, Explorer selects it and scrolls it into
view without taking the keyboard focus, replacing whatever Explorer's own
type-ahead picked. A query change cancels a pending selection immediately. A
refreshed list with no direct file or folder selected also cancels it.
Moving through the results with the arrow keys selects the same
entry in Explorer, or the subfolder that contains a deeper match. The bar closes as
soon as another program comes to the foreground: WinLauncher watches foreground
changes through Windows itself, because Qt misses the activation of a window that
WinLauncher forced to the front. Explorer completion shows matching direct folders and files
first, then matches from subfolders below a separator line; subfolder matches
always rank below every direct entry. A regular `in:` query over the catalog lists
direct entries before deeper matches; relevance orders each group, and priority classes
still come first.

Folder commands can opt into **Show in Explorer search** under Settings → Context
menu (`explorer_search`, default false). Optional **Search keywords**
(`search_keywords`, a list of nonempty single-line texts, default empty) supplement
the title; the UI separates aliases with commas. File-only commands cannot opt
in; changing **Show for** to Files clears the flag while retaining aliases.
Duplicate copies both search settings and continues to clear only the shortcut.
Older settings keep tools off without migration or automatically enabling defaults.

Only an actual Explorer typing session offers tools: the Tab-scoped launcher and
Open/Save dialogs do not. Empty queries and input containing query syntax,
including filters, exclusions, wildcards, quotes and navigation, offer none.
Titles and aliases use the existing normalized name matching; each
query term must match, taking its best title/alias score. Command lines and the
folder path never match. Tools rank by summed text score, then configuration
order; they do not create catalog entries or learn file launches.

**Fuzzy matching for tools** under Settings → Explorer & dialogs stores
`explorer_tools_fuzzy` (default false, including when missing from older settings).
With it off, terms must occur contiguously in a title or alias, ignoring case and
accents: `Cla` matches Open in Claude, `cud` does not. With it on, the existing
abbreviation and fuzzy subsequence matches also apply. This setting affects only
Explorer tool results; the file query and its matching mode are unchanged.

**Explorer tool order** under Settings → Explorer & dialogs stores
`explorer_tools_first` (default true). Tools first orders matching tools, direct
folder entries, then subfolder matches; Files first orders direct entries, tools,
then subfolder matches. The result limit applies to the combined list. Separator
lines distinguish groups; tool rows show their command icon (a terminal fallback
when unavailable) and **Run here**. Selecting a tool cancels pending Explorer
selection previews and never selects a file in Explorer.

Enter, a single click or Ctrl+1…9 closes the bar and runs the tool once in the
Explorer folder captured for that search, independently of selected files.
`{path}` and `{folder}` both name that folder and `{name}` its name, using the
existing environment expansion and quoting rules. A missing folder fails instead
of falling back to its parent. Command failures use the normal action error
reporting. Enter waits for the typed query's results, including when identical
query text changes from a Tab scope to an Explorer session. A tool's context menu
offers Run here, Copy command and Settings; clipboard and drag data contain its
expanded command line as plain text. File-only actions do not apply.

A live plugin (`Plugin.live_search`) searches by itself, such as a full-text
index or a ticket server. Only its keyword or a route's keyword asks it, in the
launcher bar; ordinary searches never do. The results then hold only its items,
in its order, without files or other plugins, so `@` changes nothing. The session
(`ui/search_session.py`) waits 300 ms after the last keystroke instead of 40 ms
and, while the shown results belong to another query, replaces them with
*Searching <label>…*. `PluginHost.live_search` runs on the `LIVE_SEARCH` pool (two
workers), never on the search workers, with a `SearchRequest` of the trimmed text
behind the keyword, the route's id and the result limit. Typing on sets
`context.cancel`; so does `search_timeout_ms` (default 5000), after which the
results say the plugin did not answer within that time and a late answer is
dropped. A `PluginError` shows its message instead of results; another exception is
logged and shown as the plugin failing to search. Items are validated like listed
ones, ranked by their position and drawn, opened, previewed and offered actions
like any plugin item. A live plugin without `refresh` (`Plugin.lists`) is never
refreshed, and its settings card leaves out In every search, Refresh every and
Refresh now; its keyword description says it searches by itself.

Plugins answer in the same row when arithmetic does not (`Plugin.answer`,
`ui/answers.py`): 60 ms after typing pauses, the trimmed text goes to each enabled
plugin that defines `answer`, in settings order, on the answer worker of its own;
the first `Answer` wins. A plugin that raises is logged and skipped. The answer
shows only while the text it answers is still the typed text; while one question
runs, typing waits for it and then asks once with the newest text. Explorer's bar
asks nothing. An answer's `result` is what Enter copies; its `detail` is shown
muted beside it.

When the query is a calculation (`winlauncher/calculator.py`), the launcher shows
its result in a row above the results and selects it: Enter or a click copies the
result, Down moves to the first result and Up from there returns to the
calculation. The search still runs. Explorer typing has no calculator. A query
counts as a calculation only with an operator, `%`, a function call or a
`0x`/`0b`/`0o` literal and only if it parses completely; lone numbers and
constants and digits joined by hyphens remain searches. `+` and `-` apply a bare
percentage to their left operand (`200 + 10%` is 220); elsewhere `x%` is x/100.
`^` and `**` are right-associative powers that bind tighter than unary minus
(`-2^2` is -4). Decimal commas are accepted outside argument lists and inside
them when `;` separates the arguments; the result then uses a decimal comma.
Results show up to 12 significant digits; integer powers beyond about 1000
digits, non-finite and complex results show nothing. The parser never evaluates
Python code.

The result context menu also offers **More options…**, Windows' own classic
context menu for the file or folder, with the entries other programs add (Open
with, Send to, 7-Zip and so on). Shift+right-click opens it directly, including
the extended entries Explorer shows with Shift. A hidden owner window passes menu
messages to the shell's IContextMenu3 so lazily filled submenus work; the bar
closes after a command runs.

A file's menu has **Open with…** below Open: Windows' own dialog
(`SHOpenWithDialog`, on a thread of its own so no launch waits for it) lets the
user pick a program, and offers to always use it for the file type. Folders and
applications have no such entry.

An application's menu has **Run as administrator** below Open, also
Ctrl+Shift+Enter as in the Start menu: the shell's `runas` verb starts the program,
shortcut or console (such as `services.msc`) after Windows' consent prompt.
Declining the prompt is no error; an elevated start counts as a launch. Like
Enter, the key waits for the typed query's results. On a folder or file it can
run an assigned menu command instead, with ordinary privileges.

A plugin item's menu has Open in its program, the plugin's own entries
(`Plugin.actions(item)`, asked on the GUI thread when the menu opens; entries that
are not usable `PluginAction` values are dropped; an entry's `icon` names a line icon
of WinLauncher or the full path of an image file, anything else shows none), Copy, then **Exclude…** if the
plugin defines `exclude`, and Settings…. An entry or Exclude… runs on the plugin
pool with the dialogs of a settings button; the bar's search stays open
meanwhile and runs again afterwards. When `exclude` returns true the item leaves
the list and the item cache at once, and the plugin refreshes. A failure is shown
like any failed action, and a message an entry returns is shown afterwards.

Below Open and Show in containing folder, the menu lists the user's own commands
from Settings → Commands: a title, a single-line command line and whether it
shows for folders, files or both; applications get none. `{path}` is the result,
`{folder}` the result if it is a folder and otherwise its folder, `{name}` its
name. `%VARIABLE%` references take the environment's value and stay as typed when
undefined. Variables expand before the placeholders, and placeholders are replaced
in one pass, so a path containing `%` or `{name}` is inserted unchanged. A drive or
share root gains a trailing `.` (`D:\.`), so `"{folder}"` never ends in `\"`, which
programs read as an escaped quote. The command line goes to CreateProcess as typed,
without a shell, with `{folder}` as the working directory and a new console for
console programs; the bar closes first, and a program that cannot start is
reported. Defaults: **Open in Windows Terminal** (`wt.exe -d "{folder}"`) and
**Open Command Prompt here** (`cmd.exe /k pushd "{folder}"`, like Explorer's own
entry; `pushd` also maps network folders), both for folders.

Each command shows an icon: its chosen `.ico`, `.png`, `.svg`, `.webp`, `.exe` or `.dll` file
(`%VARIABLES%` expand), or else the first icon of the program its command line
starts, the quoted or first word found on the PATH. An app execution alias such as
`WindowsApps\wt.exe` is an empty file, so its icon is read from the packaged
program its reparse data names. Icons load when the menu first shows them and are
kept until the commands change; a command without one shows none. In a menu with
icons, every title starts in the same column. **Duplicate** in the settings copies
the selected command below it, for variants such as Claude Code and Codex.
The menu shows the commands in the list's order; dragging one in the list moves it.

A command may use Alt, Shift, Alt+Shift, Ctrl+Shift or Ctrl+Alt (stored as
`"shortcut"`, empty for none). Modifier+Enter runs it on the selected result and
modifier+click on the clicked result (the second click of a double-click does
nothing more). Ctrl+Shift+Enter and Ctrl+Alt+Enter wait for the typed query's
results. Ctrl+Shift+Enter always runs an application as administrator. On many
layouts AltGr can also produce Ctrl+Alt.

Only Alt, Shift and Alt+Shift have numbered shortcuts. Ctrl+modifier+1…9 runs
the command on that row, so Ctrl+Alt+1 still runs the Alt command even when
another command uses Ctrl+Alt. The digit is read from the
virtual key, so Ctrl+Shift+1 (typed `!`) and Ctrl+Alt+2 (AltGr: `²`) still name
results 1 and 2. A modifier no command uses keeps its old meaning. If commands use
it but none for this result's kind (a file, an app, a website), the bar says so
and nothing runs. Saving settings refuses two commands with the same shortcut for
folders or for files; **Duplicate** leaves the copy without one. The menu shows a
command's keys beside its title, such as `Alt+Enter`.

The result context menu offers **Exclude this or a parent folder…**. A picker lists
the result itself and its parents up to the configured root (or up to, but not
including, the drive for folders outside every root), each folder with its number
of catalog entries and a file as "Only this entry". The chosen path is added to the excluded directories; a file
there excludes exactly that entry, applications and Windows tools included. For a
shortcut WinLauncher generates (Store apps, Windows tools and settings) the picker
offers only the entry itself, since its folders are switched off in Settings.
**Custom rule…** instead opens the chosen folder's path for editing, for example
into `**\patches\src`; the edited text, trimmed and unless empty, is added to the
excluded patterns.
The editor's **Preview rule…** opens a read-only tree of the entries the current
text would exclude from the current catalog, using the same pattern and
application-source rules as search. It reports file/application and folder totals,
distinguishes matches from descendants of excluded folders and shows parent
folders as context. The tree can be expanded or collapsed. Evaluation runs in the
background and closing the preview cancels it; returning to the editor preserves
the text and saves nothing. Counts cover all affected catalog entries; the tree
shows at most 2,000 entries and explicitly says when it is limited. Previously
excluded and unindexed files are outside this preview, as the dialog explains;
it does not scan disks or probe markers. Empty rules cannot be previewed or added.

## Search plugins

Plugins load once in the background after the event loop starts. File searches
work during loading. An enabled plugin's saved keyword or route shows a loading
message and keeps a pending Enter for that plugin. When loading finishes, the
visible search is reevaluated with plugins available. A missing plugin or route
cannot redirect a pending Enter to a file. Settings adds plugin pages as they
become available and honors a requested plugin page unless the user moved on.

WinLauncher ships no plugins. A plugin is a folder
`<name>/plugin.py` with an optional `<name>/plugin.toml` whose `version` is shown
in its settings card; a loose `<name>.py` file is a plugin too. Packages declaring
entry points of the group `winlauncher.plugins` load first, then every plugin of
`<data>/plugins` (installed from a source or copied in by hand), then each plugin
folder activated in a local source (`active_plugins`), from where it lies; nothing
else is loaded. Every `Plugin` subclass a module defines itself is one plugin. The
first plugin claiming an id wins. A module that fails to import or calls `sys.exit()` while loading, an id that is not
`[a-z0-9][a-z0-9_-]*`, an id already taken, an unreadable folder or manifest, a
folder with a manifest but no `plugin.py` and an activated folder that is gone are
skipped and named on the Plugins page; a skipped copy of a loaded plugin is also
named on that plugin's settings card, with its place and version. A folder that is neither is
ignored silently and an entry whose name starts with `_` is never loaded. A loaded
plugin without a settings entry is on.

The loader also rejects, with a message naming the mistake, a plugin that does not
implement `refresh`, has no label, or declares a description, icon, keyword,
keywords (or both of these), routes (ids `[a-z0-9][a-z0-9_-]*`, unique, with a
label), `round_icons`, `refresh_minutes` or `options` that WinLauncher could not use — the
settings page and every result row read these, so they are checked once instead of
failing later. A `PluginItem` whose key or name is missing or whose other fields
are not text fails its refresh. Settings buttons a plugin declares that are not
usable `PluginCommand` values are dropped. Discovery and refresh use daemon
workers, so a plugin stuck in either does not prevent WinLauncher from quitting.

Settings has one **Plugins** page: what the sources offer, the problems of the
last start, what all plugins share (**All plugins**), the source list and the
plugin folder. Each loaded plugin has a page of its own
with its card, listed indented below Plugins with the plugin's icon; these
entries show only while Plugins or one of them is chosen (a click on a page
below them folds them away once the button is released, so the clicked page stays
selected), and the entry of
a plugin whose switch is off is faded, as soon as it is switched. A card's header
shows the plugin's icon (the manifest's `icon`, else the plugin's own, else a
plug), its name and description and the on switch. A plugin that is off shows its
header only.

A card's buttons are the plugin's commands (`Plugin.commands`), in its order,
then Refresh now, then Add copy or Remove copy. A command with `shown` appears only
while `shown(context)` is true; it is asked on the GUI thread whenever the card's
status is shown: when the card is built, after each of its commands and at the
start and end of each refresh. A command without `shown` always appears, as
before `shown` existed, and a `shown` that raises is logged and shows the button.
Refresh now is disabled while the plugin refreshes and while its last refresh
raised `SetupRequired`; a successful command refreshes the plugin anyway.

**Add copy** on a card adds a further instance of that plugin to `plugin_copies`
(`id` `<plugin>~<number>`, the lowest number from 2 that is neither configured nor
loaded; `of`, the plugin; `label`, at first “<label> <number>”) and offers a
restart, as installing does; until then the card names the copies that load from
the next start. At start each copy whose plugin loaded becomes a plugin of its own:
a subclass with the copy's id and label, suggesting the plugin's keywords and route
keywords with the number appended, from the same source. A copy of a plugin that
is not loaded is listed among the problems. A copy's card has its name (shown from
the next start) and **Remove copy**, which after a confirmation hides its page and
drops the copy and its settings; it stays loaded until the next start,
which deletes the data folder of every copy no longer configured.

Settings store per plugin `id`, `enabled`, `keywords`, `routes` (route id to its
keywords), `in_search`, `refresh_minutes` (1–1440), `boost` (-100–100) and
`options` (names to booleans, integers or strings; an invalid or missing value uses
the plugin's default). Text options use a single-line field unless their
`PluginOption` declares `multiline=True`; then a plain-text box without line
wrapping preserves line breaks in the same string setting. Multiline applies
only to text defaults and defaults to `False`; existing values are not split or
converted. A plugin without an entry uses the keywords and route
keywords it suggests; an entry of 0.13 or older with one `keyword` reads as that
keyword. Keywords are letters, digits, `_` and `-`. Every keyword and route keyword
of the enabled plugins must differ from website keywords and from each other,
ignoring case and accents; a route the plugin no longer declares claims no word.

An enabled plugin refreshes 4 s after loading (or after it is enabled) if its cached
list is older than its interval, was listed by another version of the plugin (its
`plugin.toml` version, so an update's new chips or data appear) or the last refresh
failed, then at its interval. Until then the cached list stays searchable.
Saving changed options of an enabled plugin refreshes it at once, so its list follows
them, such as an exclusion list; a refresh already running is followed by another
one with the new options. Changed keywords, routes, boost or **In every search**
refresh nothing.

A settings button's command may show three dialogs, owned by the Settings
window, while its worker waits (at most 10 minutes, and never past shutdown):
`context.ask` asks for one line of text, optionally hidden as a password;
`context.choose` shows a checklist of `Choice` rows (key, label, muted detail,
ticked or not) with a filter above them and **All** / **None** helpers that tick or
untick the rows the filter shows, and returns the keys left ticked, hidden rows
included; `context.form` shows `PluginOption` fields on a card with the editors of
the plugin's settings card, each starting at its default, and returns the values
by key, validated like stored options. Cancel returns `None`. A refresh or open
call that tries one raises `SetupRequired`.
Its last list stays searchable during a refresh and after a failed one. A plugin
that needs setup loses its list. **Refresh catalog** in the tray or the bar's menu also refreshes every enabled
plugin; each plugin's settings card has **Refresh now**. A plugin lists at most 5,000 items; later items
and repeated keys are dropped.

Internet reachability is checked at startup and every 15 s on a dedicated worker:
Windows Network List Manager plus an HTTPS GET to `https://www.gstatic.com/generate_204`,
with a 2 s request timeout, expecting HTTP 204. Either success means online; two
negative results mean offline;
otherwise the status is unknown. Plugins may read the latest immutable observation
through `context.internet()`, including the individual probe results and timestamp.
It is a hint, not a guarantee of access to a particular service or VPN.

**Pause plugins without internet** (`plugins_pause_offline`, default false) under
**Plugins → All plugins** skips automatic refreshes when offline, including
queued refreshes that have not called the plugin yet. Cached results, manual
refreshes, open actions and commands keep working. Running calls are not interrupted,
and unknown status does not pause refreshes. After offline, the next online check
refreshes enabled plugins promptly; an intervening unknown check does not lose
that recovery. Plugins retain responsibility for their own backoff and timeouts.

Typed text that starts with an enabled plugin's keyword lists that plugin's items
first, searched for the words behind the keyword; without any they come in the
plugin's order. All keywords of a plugin work alike. A route's keyword does the
same with only the items whose `routes` name that route. The same text still searches the catalog, so a short keyword never
takes its word away: `tg` lists the chats and finds a file named `tg`. The prefix
`@` asks for the plugin alone and leaves the catalog out, as in `@tg anna`; an `@`
before anything else is ordinary search text. Ordinary searches add the items of
every enabled plugin with **In every search** on when they consist of words, date
filters (`after:`, `before:`, `date:`) and `sort:`, `match:`, `score:` or `low:`,
and have words or a date filter; type, extension, folder, name, size and content
filters and a scope ask for files only, and so do website keywords. An item scores the catalog's text match of each term
against its name, or against a keyword 10 points lower. A term of three letters or more that
begins a word of the plugin's label matches like a keyword too, unless the item has a
`title` of its own or every term does: `telegram anna` finds Anna, `telegram` no chat. It adds
`12 / (1 + position / 10)` for its position in the plugin's list and the plugin's
boost. Every term must match, and an excluded term in the name or keywords drops
the item. Plugin hits join the file hits by score and the result limit applies to
both.

An item may say when it last changed (`modified`, a POSIX timestamp or a
`datetime`, kept as a timestamp in the item cache). Date filters keep the items of
their period with the catalog's bounds and leave out items without a date; a date
filter without words lists the period's items in the plugin's order. `sort:modified`
puts plugin hits among the files newest first, undated ones last, and `sort:name`
by name, both after ordinary and before low results like the files. A keyword
search such as `tg date:week` applies the same to that plugin. While a date filter
is typed, dated plugin rows show their modification time like file rows.

Plugin items are ranked in Python on the search worker, and Python runs one thread
at a time, so a big plugin makes typing lag even though it searches in the
background. Filtering and ranking therefore share checkpoints between items:
after roughly 5 ms of work the worker pauses for 1 ms to let the GUI thread run.
Both stages stop when the search was typed over, keeping no plugin hits, including
when no candidates matched. Fuzzy word boundaries and letter positions are kept
per item and prepared during refresh; cached items prepare them on a background
worker after startup. Each plugin's
ranking is timed; a plugin that takes longer than **Time limit per search**
(`plugin_time_limit_ms`, 0–1000 ms, default 30, 0 turns it off) in 3 ordinary
searches in a row is left out of ordinary searches until its items change, such as
at its next refresh. Its keywords still search it. Its settings card shows the last
search time and whether it is left out. This limit evaluates completed searches;
it does not interrupt an individual search after the configured number of milliseconds.

A term that contains a digit names something — a ticket, a version, a phone
number — and is matched in one piece even in fuzzy mode: `12345` finds the ticket
12345 but not 52314, while the words of the same query keep matching loosely, so
`12345 login` and `uC halted` both work as expected. A plugin's `literal_terms`
are case-insensitive patterns naming further whole terms to match that way, such
as a ticket prefix without digits; the loader rejects a plugin whose patterns do
not compile. Quoted terms and `match:keyword` are literal as always.

A row shows "Label: name" (or the item's own title), the subtitle as its
location and the item's image. Up to three chips, colored by their tone (neutral,
info, success, warning, danger) in the active theme's colors, come first on the
second line, before the location (in a one-line Explorer row after the name);
chips that do not fit are left out whole, and the location gives way before them.
Screen readers hear the chips' texts after the label. Chips are never matched.
A plugin with `round_icons` crops images to circles and paints colored initials for items without one. Enter, a click or
Ctrl+1…9 hides the bar and runs the plugin's `open` on the action worker. The
default opens the item's target with `os.startfile`, and a failure is shown
like other failed actions. The context menu offers Open in <label> and Copy
Link; file actions and own menu commands do not apply.

Plugin files — `plugin.py`, `plugin.toml`, `catalog.toml` — are read as UTF-8,
with or without a byte order mark, and otherwise as Windows-1252; a coding
declaration in `plugin.py` comes first. Output of git and pip is decoded the same
way, and pip and pipx run with `PYTHONIOENCODING=utf-8`.

### Plugin sources

Settings store `plugin_sources`, one entry per source; the default is
WinLauncher-Plugins. An absolute drive or share path is a **local** source, read
in place; anything else is a **remote** git repository (https, SSH or `file:`
address). Entries that differ only in letter case, a trailing slash or `.git` are
the same source and may not be listed twice. A source offers plugin folders in one
of three layouts: a `catalog.toml` at its root naming the source (`name`, else its
address is shown) and the folder of its plugins (`plugins`, default `plugins`,
which must lie inside the source); the source being one plugin folder; or a folder
of plugin folders. Folders starting with `_` or without `plugin.py` are not
offered. Settings written by 0.12 or 0.13 are read as sources: their catalogs and
plugin folders become sources, and every plugin those folders loaded is activated.

**Available plugins** on the Plugins page shows every offer as a tile, as many
side by side as the window's width allows: its manifest's `icon` (an image file
inside the plugin folder; else a generic plug), `name` (else the folder name),
`version` and its state. The chosen tile's source (also its tooltip),
`description` and `requires` show below the tiles. A remote plugin is not installed, installed, has an update (the installed
version differs), or is blocked because `<data>/plugins` holds a folder of that
name that did not come from this source; a local one is active or not. A state that
changes at the next start says so. A plugin with `requires` shows the command that
installs those packages into WinLauncher's environment (`pipx inject` for a pipx
installation, else `python -m pip install` on WinLauncher's interpreter).

- **Install and activate** and **Update** (remote) ask for confirmation, install the packages,
  then copy the folder into `<data>/plugins` with an `installed-from.txt` naming
  the source, replacing an older copy in one rename. When the packages fail,
  nothing is copied and the message names the command to run.
- **Uninstall** (remote) asks, then deletes the folder; settings and data stay.
- **Activate** (local) asks, installs the packages, then adds the folder to
  `active_plugins`; **Deactivate** removes it. Both are edits of the settings,
  saved like the others. An activated folder whose source is no longer listed is
  dropped when the settings are saved.

Installed and activated plugins are on from the next start (their settings card
is switched on if it was loaded before). After a change the page offers **Restart
now**, which saves the settings first.

Sources are read at start, then checked 60 s later, every 6 hours, on **Check
now** and when a saved edit changes the list; git runs without a console and never
prompts, giving up after 120 s, and package installations give up after 600 s. A
first clone is made beside its final folder and renamed into place; while another
program (a virus scanner) still holds one of its files, the rename is retried for
10 s. A remote source that cannot be checked keeps listing what its last clone
offered, with the reason; git's message comes with a hint when it means a sign-in
git has no credentials for (such as a company login page), an untrusted
certificate or an unreachable server, and a missing git says to install it and
restart. During a check, **Check now** reads Checking… beside a spinner; then a
check mark and "Checked at HH:MM: N plugins offered", or a warning mark. After
**Check now** every source that could not be checked, and a check that failed as
a whole, is also shown in a warning dialog; an unreadable source, `catalog.toml` or manifest is named on the
page. Clones of sources no longer listed are deleted. A new version of an
installed plugin is announced once in a tray message.

## Tray, settings and autostart

The first start, recognized by a missing settings file, shows a welcome instead of
starting silently in the tray: the app icon large and centered, the shortcuts that
open the bar as key caps, the indexed folders (by their path inside the user's
profile, such as Documents, else in full; four by name, the rest counted), three
tips and a **Start with Windows** switch, on at first. **Start searching** applies
the switch and opens the bar; **Choose folders…** applies it and opens Settings on
Search folders. Later starts never show it.

Settings pages are built when first shown. **Search settings**, above the page
list (Ctrl+F), finds pages and each titled row of their cards, plugin cards
included: every typed word must appear, ignoring case, in the title, description
or page name, or start one of the setting's search words. Title matches come
first, those of search words last. Search words are other words people look for a
setting by, in English and German, such as hotkey and Tastenkürzel for Shortcuts.
Each setting declares its own beside its title (`search_words` of `Card` rows,
`PageSpec` and a plugin's `PluginOption`); they are never shown. Check for updates
and Clear search history, which people look for here, are listed with where they
are, the tray menu, and open nothing. The matches replace the page list while
text is typed, each with its page below it, and for a plugin card's rows the page
and the plugin, such as Plugins › Jira, so the plugin's name finds them
too; a plugin's card is found under Plugins and opens the plugin's page. The
first search builds the pages not shown yet. The field, with a magnifier,
is a shade off the sidebar until it has the focus; opening Settings focuses the page list. Enter or a click opens the page, scrolls to the row, showing the card's
header instead for a row hidden with a plugin that is off, and lights the row up
briefly. Enter in the field never closes Settings. Esc clears typed text first; then it closes Settings.

**Settings → General → Settings file**: **Export…** writes the settings as the
dialog shows them, edits not saved yet included, as the same JSON as `settings.json`, to
a file the user picks. **Import…** reads such a file, validated like
`settings.json`; an unreadable or unusable file changes nothing and says why.
After confirming, every setting is replaced and saved, and Settings reopens
showing them. Autostart, plugin data such as sign-ins, the catalog and the history
are not part of it.

On Windows x64, WinLauncher runs inside its own small `winlauncher.exe` host with
the WinLauncher icon and file description, so Windows can identify it separately
from Python in notification-area settings. Python and Qt remain in the existing
installation; the host does not bundle or extract them. Other architectures use
the existing Python entry point.

Starting an older Python entry point automatically installs or refreshes the host
in `~/.local/bin` (or `XDG_BIN_HOME`), with `winlauncher.cfg` beside it naming the
Python installation to start, adds that directory to the user PATH if needed,
and hands the elected application instance to it. New terminals find the command;
already open terminals may need reopening. WinLauncher's pip/pipx command shims in
that folder are replaced when they belong to this environment or their environment
no longer exists. A shim of another existing environment, unrelated commands and
other installations are left alone; the log names the blocking file and its
interpreter and suggests `pipx uninstall winlauncher`.
Autostart, Restart, plugin-installation restarts and update restarts use the host.
Python package tools continue using the real interpreter. A host setup failure is
logged and falls back to Python. Windows may require enabling the new tray entry
once because its executable path changed.

Every start also installs `WinLauncher.lnk` in the current user's Start-menu
Programs folder, with `--show`, so Windows-key search opens the launcher or shows
an already running instance. It starts the host with its icon; while the host is
not installed, it starts `pythonw -m winlauncher --show` with the host's icon, and
a later start moves it to the host. A link to a host another installation owns is
kept. This shortcut remains when autostart is disabled. Unchanged links are not
rewritten; unrelated or unreadable links are preserved, and failed saves leave the
original intact.

The tray menu offers Search, Refresh catalog, Index status, Log file (opens the
current `winlauncher.log` in the editor Windows uses for `.log` files), Settings,
Start with Windows, Clear search history, Check for updates, About, Restart and Quit. A single
click opens the launcher. Each entry shows a letter that triggers it while the menu
is open, without Ctrl, Alt or the Windows key: S Search, R Refresh catalog, I Index
status, L Log file, K Settings, W Start with Windows, C Center search bar, H Clear search
history, U updates, A About, N Restart and Q Quit. Only a left click
triggers an entry, 0.4 s after the menu became visible or 1 s while the pointer has not
moved: the tray menu opens upwards with Quit under the pointer, and a bouncing button or
a touchpad tap right after the right-click would otherwise quit. Restart starts a replacement process that waits for the
running one to release its instance lock, so two keyboard hooks never run at once. Every
restart (from the tray, or from Settings after installing, activating or copying a plugin)
reopens what was open: the search bar (`--show`) and Settings at the page shown
(`--settings PAGE`). Clear search
history asks for confirmation first and keeps favorites.

Autostart reads and writes its per-user `.lnk` through Windows' `IShellLink` and
`IPersistFile`, without Windows Script Host. Its description, launch arguments
and working directory remain unchanged. Writes
replace the file atomically; failed saves, unreadable files and unrelated
shortcuts preserve the original file.

Updates follow release tags (`vX.Y.Z`), never unreleased commits, because only a
release ships the matching prebuilt Rust engine. When git is installed, WinLauncher
asks the remote for its tags (`git ls-remote`) shortly after start and every 30
minutes and announces a release newer than its own version. A git checkout asks
its `origin`; an installed package asks the project repository. Pushing a tag
starts the workflow that tests and only then publishes the release, so a newer tag
is announced only once its Rust engine wheel exists: a HEAD request for the wheel,
without following GitHub's redirect to the download host, answers with a redirect
for a published release and 404 before. A 404 is asked again after 5 minutes;
an unreachable GitHub waits for the next regular check. A checkout then fetches
just that tag before announcing it; a failed fetch is retried with the next check.
A known release turns the tray entry into **Update to X.Y.Z…** and shows a
notification naming the version. Automatic checks continue while an update is
available, including the five-minute retry for an unpublished newer tag. An
unchanged version does not repeat the notification. Clicking the tray entry
always checks the remote again before offering the newest published release.
Cancelling the offer keeps that release available for a later attempt; it does
not skip the version. A failed check keeps the previously known offer in the tray.

In a checkout, **Check for updates** (or **Update to X.Y.Z…**) announces
"WinLauncher X.Y.Z is available" with the running version; **Show changes** expands the
release's commits, changed files and diff (cut off after 200,000 characters),
read from the fetched tag. **Update** fetches the tag again and runs
`git merge --ff-only` to it, which refuses diverged or modified checkouts instead
of merging and leaves a checkout already past the release where it is. If it
refuses because the remote's history was rewritten (no common commit), but the
checkout is unchanged, untracked files included, and its files equal a commit of
the release's new history, the update sets the checkout to the tag with
`git reset --hard` without asking and says so in its output. Otherwise a refused
update says it is usually caused by locally changed files, keeps git's output
behind **Details** and offers **Force update…**: after a confirmation it runs
`git stash push --include-untracked` and `git reset --hard` to the tag, so local
changes stay in the stash, ignored files and the settings in the data directory
are untouched, and the output starts with the previous HEAD so replaced commits
can be found. After a real update, forced or not, it marks a reinstall as pending
and offers a restart;
the next start runs `pip install -e ".[rust]"` before anything loads the old
engine, whose `.pyd` Windows locks while it runs. A failed reinstall, for example
offline, stays pending: the next starts try again, three in all, and the message
shows the command to finish it by hand. A checkout moved by hand, such as with
`git pull` or `git reset`, gets the same reinstall at its next start when the
installed `winlauncher_native` is missing, or its version differs from
WinLauncher's and an import in a separate process shows that its API does not fit
(on Windows x64 with Python before 3.15, where the `rust` extra installs it). A
fitting engine of another version, such as a local build, is kept, and that answer
is remembered for the pair of versions. Each WinLauncher version tries the
reinstall at most three times; its progress and failure messages name the Rust
engine instead of an update. For pipx and other installed
packages, WinLauncher shows the exact install command to copy instead of replacing
its own running environment. `install.ps1`, meant for `irm ... | iex`, installs or
updates to the newest release's wheel through pipx without git: it picks the newest
Python 3.11-3.14 (x64) outside a virtual environment, preferring one that uv or another
tool does not manage (`EXTERNALLY-MANAGED`, or a path under `uv\python`), installs Python with winget and
pipx with pip when missing (with `uv tool install` when uv is there, because Pythons
from uv refuse pip), closes a running instance and starts the new one. Git never prompts for credentials; a stalled git is
stopped after two minutes.

Search folders and excluded directories accept folders dragged from Explorer,
several at once; dropped files are ignored and duplicates are skipped. In every
list of Settings (folders, exclusions, folder priorities, websites and commands)
**Remove selected** asks nothing: **Undo remove** beside it brings the entries back
in their places with everything set for them, one removal after the other, until
Settings closes. Adding a folder ends it for that list, which could otherwise name a
folder twice.

Search folders groups its settings into the folders themselves, **Apps and Windows**
and **Catalog**. The full refresh interval is shown in minutes; the settings file
keeps `rescan_seconds`, and an interval of odd seconds set there stays until the
field is changed.

**Settings → Ranking** lists the folders with a priority of their own. The selected
ones get a level (High, Normal, Low, or Hidden for `ignored`) and a boost beside
the buttons, and a row shows both, such as `D:\Projects · High · +25`. Added folders
are selected, so their level can be chosen at once. **Advanced rules**, folded
below, edits the name, extension and attribute rules as JSON.

Explorer typing uses a 396-pixel-wide surface with 25-pixel one-line rows, 16-pixel
icons and up to six visible results. The search enumerates only the current
directory on its background worker and matches entry names, not the common parent
path. Which direct entries participate follows the rule for folders the user names
(see Exclusions). Folders precede files before
the result limit. Subfolder matches come from the catalog,
with its normal exclusions, and leave out the catalog's copies of direct entries;
they match the path below the searched
folder (so `invoices 2024` finds files inside such a subfolder, while the searched
folder's own name matches nothing). The live listing writes nothing to the catalog.

Consecutive keystrokes can reuse one complete local listing of up to 20,000
entries for one second. A changed folder timestamp, a watcher notification for
the directory or hiding the bar invalidates it. Size, date, content and
modification-order queries always read the directory again. Shares and mapped
network drives always get a live read. The cache limit only controls reuse.
It does not truncate direct results.

Content filters keep their Rust requirement and use the same bounded content workers.
The captured Explorer window and active-tab handles travel with the keyboard
intent. A single click or Enter on a folder uses that tab's `Navigate2` method;
stale, changed or ambiguous targets fail instead of opening another window.
File opening and global launcher actions retain their normal shell behavior.
Clearing the scope restores the global launcher and drops the Explorer target.

Start with Windows manages only `WinLauncher.lnk` in the current user's Startup known
folder; the existence of WinLauncher's own shortcut is the state shown in both the
tray and the settings dialog. The checkbox applies immediately in either place,
because it changes a file outside the settings document. A failure shows a message
and restores the checkbox to the actual shortcut state. An unrelated shortcut with
the same name is never replaced or deleted.
An existing owned shortcut is migrated to the host without changing its saved
arguments or custom data directory. An absent shortcut stays absent, and a Windows
Startup-app disable state is preserved because the shortcut filename stays the same.

Settings is a window of its own, not modal and without an owner, so the search bar
can come in front of it and stays usable, for example to try a new context-menu
command. Opening Settings, or again, which brings the open window forward, hides the
bar: the bar stays on top of every window, so whatever opened last is in front, and
the bar returns over Settings when called again. An exclusion added
from a result's menu meanwhile is saved at once and also joins the open window's
fields, so saving them later keeps it. The window opens at the size it was last
resized to, kept in `settings-window.json` beside the settings rather than in them;
a smaller screen shrinks it for that time without forgetting the size. Folder
lists never scroll sideways: a long row is shortened in the middle, and its
tooltip shows the full path. In a narrow window no button is narrower than its
label: rows of buttons, shortcut keys and row titles wrap onto further lines
instead, a path in a description breaks after a backslash, and a plugin card's
buttons sit on a line of their own below its options.

Opening any modal dialog hides the bar, even when pinned, so the new prompt is
in front. Dialogs opened from Settings or another dialog belong to that window
and are window-modal: only their owner is blocked, and the bar can be summoned
and used meanwhile, including Quick Switch in a folder picker. A dialog opened
from the bar (or without an owner) instead runs application-modal in its own
independent window. Each dialog is shown, raised and activated explicitly, so a
background failure is brought forward even when the bar was already hidden.
Nested prompts belong to the active dialog; a warning during a Settings action
belongs to Settings. These ownership and focus rules share `ui/dialogs.run_modal`.

Summoning the bar by shortcut, tray or another start while a modal dialog blocks
it keeps the bar hidden and brings that dialog's own window forward, without
changing the search text or scope. A window-modal child of an application-modal
dialog still blocks the bar; an independent Settings child does not. After an
application-wide dialog closes, the bar stays hidden until it is called again.
Exclude in a launcher result's menu is the exception: excluding is a quick aside
in a search. While the picker, its custom-rule editor or a save error is open,
the hidden search is kept, so losing focus neither ends it nor drops a folder
outside the indexed roots from the catalog. Afterwards, saved or cancelled, the
bar returns with its query, folder chip and filters, focused for typing, and
runs the query again under the saved rules. The Explorer bar stays closed after
Exclude, as after other dialogs.
Escape in the bar reaches the bar and leaves Settings and its dialogs open;
Escape in a dialog closes only that dialog with one press.

Settings saves itself: a switch, choice or list edit after 0.3 s, typed text once
typing paused for a second, and whatever still waits when the window closes. Only
changes are written, and each save applies like any other (`apply_settings`), so
a new search folder rescans then. While a change waits, the footer shows a spinner
with Saving…, then Settings saved., which fades out after 2.5 s. There is no Save
or Cancel, only **Close**. Edits
that are not valid yet, such as a website without a keyword or half-typed JSON
rules, hold back only the fields they are read with (`PageSpec.readers`): the rest
of the page and every other page is saved. The reason stands in red below the field,
and with the page's name in the footer, until the edit is valid; closing then asks
before it drops it. A website or command just added, with nothing typed yet, does not count.
A file that cannot be written is named in the footer too, without asking on close.
Quitting WinLauncher closes Settings first, saving its valid edits and dropping
others unasked. Autostart and Center search bar are no settings and apply at once.
No button in Settings becomes the dialog's default: Enter in a field neither presses
a clicked button nor closes the window, and a clicked button keeps its look and
width. Below the page list, **Open settings folder** opens the data folder and
**Show log file** selects `winlauncher.log` in Explorer, as in About. A plugin card
turns a spinner beside its status while the plugin refreshes; Refresh now is
disabled meanwhile without handing its focus to the next button.

Messages and questions use WinLauncher's own dialog instead of a stock message
box: an icon badge tinted by kind (information, question, update, success,
warning, error), a heading with the text below it, optional details behind a
link that names what a click does, and buttons that name their action. Enter
runs the filled main button; a destructive question (red button) has none, so
Enter cancels. About, Index status and the update dialogs share this look. About
names the data folder and offers **Open data folder** and **Show log file**,
which opens Explorer with `winlauncher.log` selected. Changing roots, exclusions, markers, priority rules or
application indexing restarts folder watching and rescans; changing only the result
limit, interval or input settings does not rescan and keeps an Explorer scope.
Input settings (double-Ctrl interval, Explorer typing, Quick Switch) restart the
keyboard listener.

WinLauncher searches with the Rust engine. When the extension is missing or does
not support the running Python, it searches with the Python engine, shows the
reason in the search bar and rejects `contains:` with that reason. An unexpected
Rust error is logged once per kind, and that search is repeated in Python.
`WINLAUNCHER_SEARCH_ENGINE=python` forces the Python engine; `native` requires the
Rust engine and reports its errors instead of falling back.
Settings show the engine as a chip beside the version: an orange **Rust**, or a
gray **Python** whose tooltip gives the reason.

The Rust engine selects candidates from an in-memory copy of the catalog's
entries instead of scanning the table with `LIKE` on every keystroke; it selects
exactly the rows of the candidate SQL. A search never uses a copy older than the catalog snapshot it reads:
every change to an entry increments the catalog version, and a search that sees
a newer version reloads the copy first, or uses candidate SQL while another
search is reloading it. Launch history and favorites are read fresh on every
search. `WINLAUNCHER_NATIVE_PHASE=sqlite` (candidate SQL in Rust) and `rows`
(candidate SQL in Python) select the earlier candidate sources for diagnosis.

User configuration (`settings.json`), catalog/history/favorites and diagnostics
live under `%USERPROFILE%\.WinLauncher` by default; `--data-dir` selects an isolated
directory. Existing LocalAppData settings and SQLite state are copied once, with
the originals retained. Logs rotate at 5 MB with five backups. Search timing,
shortcut dispatch, focus-owner changes and UI pauses are logged without recording
query text or window titles. Shell icon retrieval must not block the GUI thread.

WinLauncher starts in the tray without showing the search bar; `--show` opens it
right away, and it also opens when no system tray is available. A second start for
the same data directory shows the running launcher, unless it was started with
`--background`, in which case it exits without changing the window. `--settings
PAGE` opens Settings at the page of that title, a plugin's included, ignoring case
(an unknown title keeps the page shown, General in a new window), in a first start as in the
running instance; `--restart` asks the running instance to restart as its tray's
Restart does, and starts WinLauncher when none runs. Either second start exits at
once.
