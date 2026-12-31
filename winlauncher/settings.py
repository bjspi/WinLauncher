"""User settings: validated value object and its JSON file."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from enum import StrEnum
from pathlib import Path

from winlauncher.atomic import write_text
from winlauncher.catalog.exclusions import DEFAULT_MARKER_FILES, ExclusionPolicy
from winlauncher.catalog.model import (
    FOLDER_DEPTH_RANGE,
    PROJECT_ATTRIBUTE,
    FolderDepth,
    normalize,
    path_key,
)
from winlauncher.catalog.priority import (
    AttributePriority,
    ExtensionPriority,
    FolderPriority,
    NamePriority,
    PriorityPolicy,
    PriorityRule,
    SearchPriority,
)
from winlauncher.commands import DEFAULT_MENU_COMMANDS, MenuCommand
from winlauncher.plugins.config import DEFAULT_SOURCES, PluginConfig, PluginCopy, source_key
from winlauncher.plugins.folders import OfferedPlugin, SourceError, read_source
from winlauncher.websites import DEFAULT_WEBSITES, WebsiteShortcut

DEFAULT_DOUBLE_CTRL_MS = 350
DOUBLE_CTRL_RANGE_MS = (150, 800)
# How long the launcher stays open without focus; 0 keeps it open. With a query
# typed it waits longer: the search may still be of use.
DEFAULT_AUTO_HIDE_SECONDS = 1.5
AUTO_HIDE_RANGE_SECONDS = (0, 60)
DEFAULT_AUTO_HIDE_TYPED_SECONDS = 30.0
AUTO_HIDE_TYPED_RANGE_SECONDS = (0, 600)
RESCAN_RANGE_SECONDS = (30, 86400)
RESULT_LIMIT_RANGE = (10, 200)
DEFAULT_CONTENT_SEARCH_THREADS = 4
CONTENT_SEARCH_THREADS_RANGE = (1, 16)
# How much an on-demand search reads (`search.on_demand`). 100,000 entries take 50-100 MB
# and lengthen each search by about 0.2 s.
DEFAULT_ON_DEMAND_MAX_ENTRIES = 200_000
ON_DEMAND_MAX_ENTRIES_RANGE = (10_000, 1_000_000)
DEFAULT_ON_DEMAND_MAX_SECONDS = 15
ON_DEMAND_MAX_SECONDS_RANGE = (5, 120)
BOOST_RANGE = (-100, 100)
# How long one plugin may rank its items in an ordinary search (`plugins.budget`);
# 0 turns the limit off. The catalog search itself takes 10-30 ms.
DEFAULT_PLUGIN_TIME_LIMIT_MS = 30
PLUGIN_TIME_LIMIT_RANGE_MS = (0, 1000)
LEGACY_PLUGIN_FIELDS = ("plugin_paths", "plugin_catalogs")  # Replaced by plugin sources.
# Excluded names; matching directories also exclude their whole subtree.
DEFAULT_EXCLUDED_PATTERNS = (
    # Version control, including copies such as .git_old (and .github)
    ".git*",
    ".svn",
    ".hg",
    # Python
    "__pycache__",
    ".venv",
    "venv",
    ".ruff_cache",
    ".mypy_cache",
    ".dmypy_cache",
    ".pytype",
    ".pyre",
    ".pyright",
    ".basedpyright",
    ".pylint.d",
    ".pylint_cache",
    ".lint_cache",
    ".pytest_cache",
    "pytest-cache-files-*",
    ".tox",
    ".nox",
    ".hypothesis",
    ".ipynb_checkpoints",
    ".eggs",
    "*.egg-info",
    # JavaScript
    "node_modules",
    ".next",
    ".parcel-cache",
    # Build output and build-tool caches (Gradle, Android, CMake)
    "build",
    "dist",
    ".gradle",
    ".cxx",
    ".externalNativeBuild",
    # IDE state
    ".vs",
    ".idea",
    # Windows
    "*.lnk",
    "~$*",  # Office lock/owner files.
    "$Recycle.Bin",
    "System Volume Information",
)
_USER_SHELL_FOLDERS = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
# Desktop, Documents and Downloads; values may point to redirected or OneDrive folders.
_DEFAULT_SHELL_FOLDERS = ("Desktop", "Personal", "{374DE290-123F-4565-9164-39C4925E467B}")


def default_roots() -> tuple[str, ...]:
    home = Path.home()
    folders = [home / name for name in ("Desktop", "Documents", "Downloads")]
    folders.extend(_redirected_shell_folders())
    return tuple(dict.fromkeys(str(folder) for folder in folders if folder.is_dir()))


def _redirected_shell_folders() -> list[Path]:
    if os.name != "nt":
        return []
    import winreg

    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, _USER_SHELL_FOLDERS)
    except OSError:
        return []
    folders = []
    with key:
        for name in _DEFAULT_SHELL_FOLDERS:
            try:
                value = winreg.QueryValueEx(key, name)[0]
            except OSError:
                continue
            folders.append(Path(os.path.expandvars(value)))
    return folders


def _require_range(value: int, bounds: tuple[int, int], message: str) -> None:
    low, high = bounds
    if not low <= value <= high:
        raise ValueError(message.format(low=low, high=high))


class Appearance(StrEnum):
    """Light or dark colors; `system` follows the Windows setting."""

    SYSTEM = "system"
    LIGHT = "light"
    DARK = "dark"


class WindowsSettingsDetail(StrEnum):
    """Which Windows settings are indexed: whole pages, or also each single setting."""

    PAGES = "pages"
    EVERY_SETTING = "every-setting"


# Code projects' folders lifted, as `rank_code_projects` asks; scans mark them. Only
# points, not the high class: its band would put every project whose path merely
# contains the query above a better match, such as an exact name.
PROJECT_RANKING = AttributePriority(PROJECT_ATTRIBUTE, 45)


@dataclass(frozen=True, slots=True)
class Settings:
    roots: tuple[str, ...] = field(default_factory=default_roots)
    # Search folders listed only some levels deep, such as D:\Projects with 3.
    folder_depths: tuple[FolderDepth, ...] = ()
    # Code projects (a folder with .git, pyproject.toml, package.json …) listed with
    # their top level only, wherever they lie; off by default.
    code_projects_top_level: bool = False
    # Lift code projects' folders in the results by a numeric priority weight.
    rank_code_projects: bool = False
    excluded_paths: tuple[str, ...] = ()
    excluded_patterns: tuple[str, ...] = DEFAULT_EXCLUDED_PATTERNS
    marker_files: tuple[str, ...] = DEFAULT_MARKER_FILES
    # A marked folder stays findable itself; only what is inside it is skipped.
    keep_marked_folders: bool = False
    folder_priorities: tuple[FolderPriority, ...] = ()
    name_priorities: tuple[NamePriority, ...] = ()
    extension_priorities: tuple[ExtensionPriority, ...] = ()
    attribute_priorities: tuple[AttributePriority, ...] = ()
    index_apps: bool = True
    # Control Panel tasks, Settings pages, management consoles and system programs.
    index_windows_tools: bool = True
    # Their English names too, for Windows in another language.
    windows_tools_english: bool = False
    # A `WindowsSettingsDetail`; a string in the JSON file.
    windows_settings_detail: str = WindowsSettingsDetail.EVERY_SETTING.value
    explorer_typing: bool = True
    explorer_tools_first: bool = True
    explorer_tools_fuzzy: bool = False
    # Subfolders of an Explorer folder on a share or mapped drive outside every search
    # folder are scanned only when this is on; its direct entries are always listed.
    explorer_scan_network: bool = False
    # Open and Save dialogs: typing searches their folder, Ctrl+G shows Explorer's folder.
    quick_switch: bool = True
    double_ctrl_ms: int = DEFAULT_DOUBLE_CTRL_MS
    # Hide the launcher after it lost focus: empty after the first delay, else the second.
    auto_hide_seconds: float = DEFAULT_AUTO_HIDE_SECONDS
    auto_hide_typed_seconds: float = DEFAULT_AUTO_HIDE_TYPED_SECONDS
    # Alt+P (or F3) shows the selected file beside the results; off until the user wants it.
    file_preview: bool = False
    # Folder watching applies changes live; the full rescan only repairs missed events.
    rescan_seconds: int = 1800
    max_results: int = 60
    content_search_threads: int = DEFAULT_CONTENT_SEARCH_THREADS
    # Searches in an excluded or unindexed folder read its subfolders on demand.
    on_demand_search: bool = True
    # Keep what they read in memory after the bar closed, for the next search there.
    on_demand_keep: bool = True
    on_demand_max_entries: int = DEFAULT_ON_DEMAND_MAX_ENTRIES
    on_demand_max_seconds: int = DEFAULT_ON_DEMAND_MAX_SECONDS
    websites: tuple[WebsiteShortcut, ...] = DEFAULT_WEBSITES
    # Own entries in the result context menu, in menu order.
    menu_commands: tuple[MenuCommand, ...] = DEFAULT_MENU_COMMANDS
    appearance: str = Appearance.SYSTEM.value  # An `Appearance`; a string in the JSON file.
    # The settings of loaded plugins; a plugin without an entry uses its defaults.
    plugins: tuple[PluginConfig, ...] = ()
    # A plugin slower than this in ordinary searches is left out of them for a while.
    plugin_time_limit_ms: int = DEFAULT_PLUGIN_TIME_LIMIT_MS
    # Only automatic refreshes pause; local/VPN-only plugins may still work offline.
    plugins_pause_offline: bool = False
    # Where plugins come from: git repositories to install from, and local folders.
    plugin_sources: tuple[str, ...] = DEFAULT_SOURCES
    # Plugin folders of local sources, loaded from where they lie. Read once at start.
    active_plugins: tuple[str, ...] = ()
    # Further instances of loaded plugins, such as a second Jira. Read once at start.
    plugin_copies: tuple[PluginCopy, ...] = ()

    def __post_init__(self) -> None:
        if self.appearance not in tuple(Appearance):
            raise ValueError(f"Appearance must be one of {', '.join(Appearance)}.")
        if self.windows_settings_detail not in tuple(WindowsSettingsDetail):
            raise ValueError(
                f"Windows settings detail must be one of {', '.join(WindowsSettingsDetail)}."
            )
        self._validate_limits()
        self._validate_paths()
        self._validate_markers()
        self._validate_priority_rules()
        self._validate_websites()
        self._validate_plugins()

    @property
    def indexing_key(self) -> tuple:
        """Settings that change catalog membership or stored metadata."""
        return (
            self.roots,
            self.folder_depths,
            self.code_projects_top_level,
            self.excluded_paths,
            self.excluded_patterns,
            self.marker_files,
            self.keep_marked_folders,
            self.folder_priorities,
            self.name_priorities,
            self.extension_priorities,
            self.attribute_priorities,
            self.index_apps,
            self.index_windows_tools,
            self.windows_tools_english,
            self.windows_settings_detail,
        )

    @property
    def input_key(self) -> tuple:
        """Settings that the global keyboard listener reads at start."""
        return self.double_ctrl_ms, self.explorer_typing, self.quick_switch

    def folder_depth_by_key(self) -> dict[str, int]:
        """The depth of each limited search folder, by its path key."""
        return {path_key(rule.path): rule.levels for rule in self.folder_depths}

    def exclusions(self, *, raise_marker_errors: bool = False) -> ExclusionPolicy:
        return ExclusionPolicy(
            self.excluded_paths,
            self.excluded_patterns,
            self.marker_files,
            raise_marker_errors,
            self.keep_marked_folders,
        )

    def priorities(self) -> PriorityPolicy:
        lift = (PROJECT_RANKING,) if self.rank_code_projects else ()
        return PriorityPolicy(
            self.folder_priorities,
            self.name_priorities,
            self.extension_priorities,
            (*self.attribute_priorities, *lift),
        )

    def _validate_limits(self) -> None:
        if type(self.content_search_threads) is not int:
            raise ValueError("Content search threads must be an integer.")
        _require_range(
            self.content_search_threads,
            CONTENT_SEARCH_THREADS_RANGE,
            "Content search threads must be between {low} and {high}.",
        )
        _require_range(
            self.on_demand_max_entries,
            ON_DEMAND_MAX_ENTRIES_RANGE,
            "The on-demand search must stop after {low} to {high} entries.",
        )
        _require_range(
            self.on_demand_max_seconds,
            ON_DEMAND_MAX_SECONDS_RANGE,
            "The on-demand search must stop after {low} to {high} seconds.",
        )
        _require_range(
            self.double_ctrl_ms,
            DOUBLE_CTRL_RANGE_MS,
            "Double-Ctrl interval must be between {low} and {high} ms.",
        )
        _require_range(
            self.auto_hide_seconds,
            AUTO_HIDE_RANGE_SECONDS,
            "Auto-close delay must be between {low} and {high} seconds.",
        )
        _require_range(
            self.auto_hide_typed_seconds,
            AUTO_HIDE_TYPED_RANGE_SECONDS,
            "Auto-close delay with a query must be between {low} and {high} seconds.",
        )
        _require_range(
            self.rescan_seconds,
            RESCAN_RANGE_SECONDS,
            "Scan interval must be between {low} and {high} seconds.",
        )
        _require_range(
            self.max_results, RESULT_LIMIT_RANGE, "Result limit must be between {low} and {high}."
        )
        _require_range(
            self.plugin_time_limit_ms,
            PLUGIN_TIME_LIMIT_RANGE_MS,
            "The plugin time limit must be between {low} and {high} ms.",
        )

    def _validate_paths(self) -> None:
        if not all(Path(p).is_absolute() for p in (*self.roots, *self.excluded_paths)):
            raise ValueError("Search roots and excluded paths must be absolute.")
        if not all(
            isinstance(rule.path, str) and Path(rule.path).is_absolute()
            for rule in self.folder_priorities
        ):
            raise ValueError("Priority folders must be absolute paths.")
        low, high = FOLDER_DEPTH_RANGE
        for rule in self.folder_depths:
            if not isinstance(rule.path, str) or not Path(rule.path).is_absolute():
                raise ValueError("Folder depths must name absolute paths.")
            if type(rule.levels) is not int or not low <= rule.levels <= high:
                raise ValueError(f"A folder's depth must be {low} to {high} levels.")
        sources = [source_key(source) for source in self.plugin_sources]
        if not all(sources):
            raise ValueError("Plugin sources need a repository address or a folder.")
        if len(set(sources)) != len(sources):
            raise ValueError("A plugin source is listed twice.")
        if not all(Path(folder).is_absolute() for folder in self.active_plugins):
            raise ValueError("Activated plugin folders must be absolute paths.")
        if len({path_key(folder) for folder in self.active_plugins}) != len(self.active_plugins):
            raise ValueError("A plugin folder is activated twice.")

    def _validate_markers(self) -> None:
        for marker in self.marker_files:
            if not marker or marker in (".", "..") or any(c in marker for c in "/\\:*?"):
                raise ValueError("Markers must be simple file names.")

    def _validate_websites(self) -> None:
        keywords = set()
        for site in self.websites:
            keyword = normalize(site.keyword)
            if keyword in keywords:
                raise ValueError(
                    f"The website keyword {site.keyword!r} is used twice; "
                    "keywords must differ in more than letter case."
                )
            keywords.add(keyword)

    def _validate_plugins(self) -> None:
        copies = [copy.id for copy in self.plugin_copies]
        if len(set(copies)) != len(copies):
            raise ValueError("A plugin copy is listed twice.")
        ids = set()
        keywords = {normalize(site.keyword) for site in self.websites}
        for plugin in self.plugins:
            if plugin.id in ids:
                raise ValueError(f"The plugin {plugin.id!r} is configured twice.")
            ids.add(plugin.id)
            _require_range(
                plugin.boost, BOOST_RANGE, "Plugin boosts must be between {low} and {high}."
            )
            if not plugin.enabled:
                continue  # A plugin that is off does not claim its words.
            route_words = (word for words in plugin.routes.values() for word in words)
            for word in (*plugin.keywords, *route_words):
                if normalize(word) in keywords:
                    raise ValueError(
                        f"The keyword {word!r} of plugin {plugin.id} is already used by a "
                        "website, another plugin or another of its keywords."
                    )
                keywords.add(normalize(word))

    def _validate_priority_rules(self) -> None:
        for rule in self._all_priority_rules():
            if type(rule.weight) is not int:
                raise ValueError("Priority boosts must be integers.")
            _require_range(
                rule.weight, BOOST_RANGE, "Priority boosts must be between {low} and {high}."
            )
            if rule.search_priority not in tuple(SearchPriority):
                raise ValueError(
                    "Search priority must be one of: " + ", ".join(SearchPriority) + "."
                )
        for rule in self.attribute_priorities:
            if type(rule.mask) is not int or rule.mask <= 0:
                raise ValueError("Attribute priority masks must be positive integers.")
        if not all(isinstance(rule.extension, str) for rule in self.extension_priorities):
            raise ValueError("Priority extensions must be text.")
        for rule in self.name_priorities:
            if not isinstance(rule.pattern, str):
                raise ValueError("Filename priority patterns must be text.")
            if type(rule.files) is not bool or type(rule.folders) is not bool:
                raise ValueError("Filename rule files/folders flags must be JSON booleans.")
        self.priorities()  # Compiles filename expressions; raises ValueError if invalid.

    def _all_priority_rules(self) -> tuple[PriorityRule, ...]:
        return (
            *self.folder_priorities,
            *self.name_priorities,
            *self.extension_priorities,
            *self.attribute_priorities,
        )


_RULE_TYPES = {
    "folder_priorities": FolderPriority,
    "name_priorities": NamePriority,
    "extension_priorities": ExtensionPriority,
    "attribute_priorities": AttributePriority,
}


def priority_rules(name: str, entries: object) -> tuple:
    """Build the rules stored under settings field `name` from JSON values."""
    rule_type = _RULE_TYPES[name]
    if not isinstance(entries, list):
        raise ValueError(f"{name} must be a list of objects.")
    rules = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ValueError(f"{name}[{index}] must be an object.")
        try:
            rules.append(rule_type(**entry))
        except TypeError as exc:
            raise ValueError(f"{name}[{index}]: {exc}") from None
    return tuple(rules)


def settings_from_json(data: object) -> Settings:
    """Missing fields keep their defaults; present fields must have the default's type."""
    if not isinstance(data, dict):
        raise ValueError("The settings file must contain a JSON object.")
    data = _with_auto_hide_delays(_with_plugin_sources(data))
    values = {}
    for setting in fields(Settings):
        if setting.name in data:
            values[setting.name] = _setting_value(setting.name, data[setting.name])
    return Settings(**values)


def _with_plugin_sources(data: dict) -> dict:
    """Settings of 0.12 and 0.13 as plugin sources, so no plugin in use disappears.

    They listed plugin folders, which loaded every plugin in them, apart from
    plugin catalogs. Both become sources, and the folders' plugins stay activated.
    """
    if "plugin_sources" in data or not any(key in data for key in LEGACY_PLUGIN_FIELDS):
        return data
    catalogs = data.get("plugin_catalogs", list(DEFAULT_SOURCES))
    folders = data.get("plugin_paths", [])
    for name, value in (("plugin_catalogs", catalogs), ("plugin_paths", folders)):
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ValueError(f"{name} must be a list of strings.")
    active = [str(plugin.folder) for folder in folders for plugin in _offered(Path(folder))]
    return {**data, "plugin_sources": [*catalogs, *folders], "active_plugins": active}


def _with_auto_hide_delays(data: dict) -> dict:
    """Settings up to 0.22 turned auto-closing off by a switch; now delays of 0 do."""
    if data.get("auto_hide") is not False:
        return data
    return {**data, "auto_hide_seconds": 0.0, "auto_hide_typed_seconds": 0.0}


def _with_plugin_keywords(entry: dict) -> dict:
    """A plugin entry of 0.13 or older named one `keyword`; now there are `keywords`."""
    if "keyword" not in entry:
        return entry
    upgraded = {key: value for key, value in entry.items() if key != "keyword"}
    keyword = entry["keyword"]
    upgraded.setdefault("keywords", [keyword] if keyword else [])
    return upgraded


def _offered(folder: Path) -> tuple[OfferedPlugin, ...]:
    try:
        return read_source(folder).plugins
    except SourceError:
        return ()  # A folder that is gone offers nothing to keep.


# Settings fields holding a list of records, with the record type and its name in messages.
_RECORD_TYPES = {
    "folder_depths": (FolderDepth, "folder depth"),
    "websites": (WebsiteShortcut, "website"),
    "menu_commands": (MenuCommand, "command"),
    "plugins": (PluginConfig, "plugin"),
    "plugin_copies": (PluginCopy, "plugin copy"),
}


def _setting_value(name: str, value: object) -> object:
    if name in _RECORD_TYPES:
        record_type, label = _RECORD_TYPES[name]
        if not isinstance(value, list) or not all(isinstance(entry, dict) for entry in value):
            raise ValueError(f"{name} must be a list of objects.")
        if name == "plugins":
            value = [_with_plugin_keywords(entry) for entry in value]
        try:
            return tuple(record_type(**entry) for entry in value)
        except TypeError as exc:
            raise ValueError(f"Invalid {label}: {exc}") from None
    if name in _RULE_TYPES:
        return priority_rules(name, value)
    default = getattr(_DEFAULTS, name)
    if isinstance(default, tuple):
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ValueError(f"{name} must be a list of strings.")
        return tuple(value)
    if type(default) is float and type(value) is int:
        value = float(value)  # Whole seconds, as earlier versions wrote them.
    if type(value) is not type(default):
        raise ValueError(f"{name} must be a {type(default).__name__}.")
    return value


_DEFAULTS = Settings(roots=())


def read_exported_settings(path: Path) -> Settings:
    """Settings exported from WinLauncher, here or on another computer.

    Raises OSError when the file cannot be read and ValueError when it holds no
    usable settings, with a message for the user; nothing is applied then.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{path.name} is not a WinLauncher settings file: {exc}") from exc
    try:
        return settings_from_json(data)
    except ValueError as exc:
        raise ValueError(f"{path.name} holds settings WinLauncher cannot use: {exc}") from exc


class SettingsFile:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> Settings:
        if not self.path.exists():
            return Settings()
        return settings_from_json(json.loads(self.path.read_text(encoding="utf-8")))

    def save(self, settings: Settings) -> None:
        """Write atomically so a crash never leaves a truncated settings file."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(asdict(settings), ensure_ascii=False, indent=2)
        write_text(self.path, text)
