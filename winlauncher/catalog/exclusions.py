"""Exclusion rules shared by indexing, change monitoring and search."""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from winlauncher.catalog import long_paths
from winlauncher.catalog.model import normalize, path_key

DEFAULT_MARKER_FILES = (
    ".nobackup",
    ".no-backup",
    # Python and Conda environments under any folder name.
    "pyvenv.cfg",
    "conda-meta",
)
_GLOB_CHARACTERS = frozenset("*?[")
_SEPARATORS = re.compile(r"[\\/]+")
_ANY_FOLDERS = "(?:/[^/]+)*"


@dataclass(slots=True)
class ExclusionPolicy:
    """Excluded paths, file/folder name patterns and marker files.

    A marker file excludes its directory and the entire subtree. With
    `keep_marked_folders`, the marked directory itself stays an allowed entry and
    only what is inside it is excluded: `allows` answers for the folder as an
    entry, `allows_contents` for what lies inside it. Marker probes are cached
    per policy instance, so create a fresh policy per scan, search or
    notification batch (see `fresh`).

    If a marker cannot be probed, indexing must keep the previous snapshot of
    that subtree (`raise_marker_errors=True` propagates the OSError), while
    search fails closed and treats the directory as excluded.
    """

    paths: tuple[str, ...] = ()
    patterns: tuple[str, ...] = ()
    markers: tuple[str, ...] = DEFAULT_MARKER_FILES
    raise_marker_errors: bool = False
    keep_marked_folders: bool = False
    _excluded_keys: tuple[str, ...] = field(init=False, repr=False)
    _marker_names: frozenset[str] = field(init=False, repr=False)
    _plain_names: frozenset[str] = field(init=False, repr=False)
    # Scans match every entry, so all globs are tried as one expression, and a path is
    # only matched if its name fits the last part of some path pattern.
    _name_glob: re.Pattern[str] | None = field(init=False, repr=False)
    _path_glob: re.Pattern[str] | None = field(init=False, repr=False)
    _path_glob_names: re.Pattern[str] | None = field(init=False, repr=False)
    _directory_cache: dict[Path, bool] = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self) -> None:
        self._excluded_keys = tuple(path_key(p) for p in self.paths)
        self._marker_names = frozenset(marker.casefold() for marker in self.markers)
        patterns = [normalize(p).replace("\\", "/") for p in self.patterns]
        path_patterns = [p for p in patterns if "/" in p]
        name_patterns = [p for p in patterns if "/" not in p]
        self._plain_names = frozenset(p for p in name_patterns if not _is_glob(p))
        self._name_glob = _any_of(fnmatch.translate(p) for p in name_patterns if _is_glob(p))
        self._path_glob = _any_of(_path_regex(p) for p in path_patterns)
        self._path_glob_names = _any_of(_last_name_regex(p) for p in path_patterns)

    def fresh(self) -> ExclusionPolicy:
        """The same rules with an empty marker cache."""
        return ExclusionPolicy(
            self.paths,
            self.patterns,
            self.markers,
            self.raise_marker_errors,
            self.keep_marked_folders,
        )

    def allows(self, path: Path, *, directory: bool = False, application: bool = False) -> bool:
        """`application` marks Start-menu and App Paths entries: file-name patterns such
        as `*.lnk` never hide them, while folder rules and markers still apply."""
        if self.excludes_path(path):
            return False
        if not directory and not application and self._matches_pattern(path):
            return False
        if directory and self.keep_marked_folders:
            return self._allows_directory(path.parent) and not self._matches_pattern(path)
        return self._allows_directory(path if directory else path.parent)

    def allows_contents(self, folder: Path) -> bool:
        """Whether entries inside `folder` may be listed, and the folder scanned."""
        return not self.excludes_path(folder) and self._allows_directory(folder)

    def allows_listed(self, path: Path, *, directory: bool) -> bool:
        """Whether the live listing of a folder the user opened shows its entry `path`.

        What excludes the opened folder or one above it does not count there. Folders
        always show, as in Explorer; a file is left out if a rule names it itself.
        """
        if directory:
            return True
        return not self.excludes_exactly(path_key(path)) and not self._matches_pattern(path)

    def excludes_exactly(self, identity: str) -> bool:
        """Whether the path with this `path_key` is excluded itself, not just a parent."""
        return identity in self._excluded_keys

    def is_marker(self, entry_name: str) -> bool:
        """Whether an entry of this name excludes the folder it lies in."""
        return entry_name.casefold() in self._marker_names

    def excludes_path(self, path: Path) -> bool:
        """Check explicit path exclusions, independent of patterns and markers."""
        return bool(self._excluded_keys) and path_key(path).startswith(self._excluded_keys)

    def excluded_names(self, folder: Path) -> Callable[[str], bool]:
        """Match directory entries before building paths or reading metadata.

        A listing shares the normalized parent across all its names. The separator
        is a Unicode normalization boundary, so each name can be normalized alone.
        """
        prefix = _pattern_path(folder) + "/" if self._path_glob else ""

        def matches(entry_name: str) -> bool:
            name = normalize(entry_name)
            if self._matches_name(name):
                return True
            return self._ends_path_pattern(name) and self._matches_path(prefix + name)

        return matches

    def _allows_directory(self, folder: Path) -> bool:
        cached = self._directory_cache.get(folder)
        if cached is not None:
            return cached
        allowed = (
            self._allows_parent(folder)
            and not self._matches_pattern(folder)
            and not self.has_marker(folder)
        )
        self._directory_cache[folder] = allowed
        return allowed

    def _allows_parent(self, folder: Path) -> bool:
        return folder.parent == folder or self._allows_directory(folder.parent)

    def _matches_pattern(self, path: Path) -> bool:
        return self._matches_name(normalize(path.name)) or (
            self._path_glob is not None and self._matches_path(_pattern_path(path))
        )

    def _matches_name(self, name: str) -> bool:
        return name in self._plain_names or _fits(self._name_glob, name)

    def _ends_path_pattern(self, name: str) -> bool:
        """Whether some path pattern could match a path with this last component."""
        return _fits(self._path_glob_names, name)

    def _matches_path(self, path: str) -> bool:
        return _fits(self._path_glob, path)

    def has_marker(self, folder: Path) -> bool:
        """Whether a marker file in `folder` itself excludes it; asks the disk."""
        for marker in self.markers:
            try:
                long_paths.stat(folder / marker)
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError:
                if self.raise_marker_errors:
                    raise
                return True  # Fail closed: an unreadable marker may exist.
            return True
        return False


def _pattern_path(path: Path) -> str:
    return _SEPARATORS.sub("/", "/" + normalize(str(path))).rstrip("/")


def _is_glob(pattern: str) -> bool:
    return not _GLOB_CHARACTERS.isdisjoint(pattern)


def _any_of(expressions: Iterable[str]) -> re.Pattern[str] | None:
    """One pattern that matches what any of the expressions does; None without any."""
    alternatives = [f"(?:{expression})" for expression in expressions]
    return re.compile("|".join(alternatives)) if alternatives else None


def _fits(pattern: re.Pattern[str] | None, text: str) -> bool:
    return pattern is not None and pattern.fullmatch(text) is not None


def _path_regex(pattern: str) -> str:
    """Match a path pattern against `/`-prefixed paths such as `/c:/work/app`.

    `*`, `?` and `[…]` stay within one folder name and `**` spans any number of
    folders. Patterns starting with a drive or a separator are anchored at the
    root; others match the trailing folders of a path, so `android/**/build`
    excludes every `build` folder somewhere below any `android` folder.
    """
    segments = _pattern_segments(pattern)
    anchored = pattern.startswith("/") or segments[0].endswith(":")
    regex = "" if anchored else _ANY_FOLDERS
    for segment in segments:
        regex += _ANY_FOLDERS if segment == "**" else "/" + _segment_regex(segment)
    return regex


def _last_name_regex(pattern: str) -> str:
    """What the last component of a path matching `pattern` looks like."""
    last = _pattern_segments(pattern)[-1]
    return "[^/]*" if last == "**" else _segment_regex(last)


def _pattern_segments(pattern: str) -> list[str]:
    return _SEPARATORS.sub("/", pattern).strip("/").split("/")


def _segment_regex(segment: str) -> str:
    """fnmatch semantics for one folder name; wildcards never match `/`."""
    regex, index = [], 0
    while index < len(segment):
        char = segment[index]
        index += 1
        if char == "*":
            regex.append("[^/]*")
        elif char == "?":
            regex.append("[^/]")
        elif char == "[" and (end := _set_end(segment, index)) is not None:
            regex.append(_set_regex(segment[index:end]))
            index = end + 1
        else:
            regex.append(re.escape(char))
    return "".join(regex)


def _set_end(segment: str, start: int) -> int | None:
    """Index of the `]` closing a set that starts at `start`, as fnmatch reads it.

    A `]` directly after `[` or `[!` is a member, not the end.
    """
    index = start
    if segment.startswith("!", index):
        index += 1
    if segment.startswith("]", index):
        index += 1
    end = segment.find("]", index)
    return end if end >= 0 else None


def _set_regex(body: str) -> str:
    """A regex class for an fnmatch set such as `a-z`, `!0-9` or `]x`.

    Like fnmatch, reversed ranges such as `z-a` match nothing instead of failing,
    and `-` at either end is literal. A negated set never matches `/`.
    """
    negated = body.startswith("!")
    if negated:
        body = body[1:]
    members, index = [], 0
    while index < len(body):
        if index + 2 < len(body) and body[index + 1] == "-":
            low, high = body[index], body[index + 2]
            if low <= high:
                members.append(f"{re.escape(low)}-{re.escape(high)}")
            index += 3
        else:
            members.append(re.escape(body[index]))
            index += 1
    if negated:
        return f"[^/{''.join(members)}]"
    return f"[{''.join(members)}]" if members else "(?!)"
