"""The plugin interface: what a plugin delivers and what WinLauncher gives it.

A plugin lists items, such as Telegram chats, on a worker thread of its own.
WinLauncher keeps the latest list, searches it together with the catalog, shows
each item with the plugin's label and icon, and asks the plugin to open the
chosen one. Nothing here imports Qt or Win32, so plugins stay testable.

A minimal plugin, saved as `<data directory>/plugins/notes.py`:

    from winlauncher.plugins.api import Plugin, PluginItem

    class Notes(Plugin):
        id = "notes"
        label = "Note"

        def refresh(self, context):
            return [PluginItem("1", "Shopping list", target="C:/Notes/shopping.txt")]
"""

from __future__ import annotations

import logging
import math
import os
import re
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path, PureWindowsPath
from typing import ClassVar, Protocol

from winlauncher.connectivity import InternetState
from winlauncher.connectivity import InternetStatus as InternetStatus

PLUGIN_ID = re.compile(r"[a-z0-9][a-z0-9_-]*")
OptionValue = bool | int | str
# What plugin code may raise on the GUI thread without taking WinLauncher down. It
# includes SystemExit, because a library's sys.exit() would otherwise end the program.
PLUGIN_FAILURES = (Exception, SystemExit)


class PluginError(Exception):
    """A failure the plugin explains to the user, such as an expired sign-in."""


class SetupRequired(PluginError):
    """The plugin cannot list anything until the user sets it up in Settings."""


class ChipTone(StrEnum):
    """What a chip says; the launcher picks the color that suits the active theme."""

    NEUTRAL = "neutral"  # Gray: a type, a label, a state with no judgement such as "To Do".
    INFO = "info"  # Blue: work going on, such as "In Progress".
    SUCCESS = "success"  # Green: done, approved, online.
    WARNING = "warning"  # Orange: waiting, due soon, needs attention.
    DANGER = "danger"  # Red: blocked, failed, overdue.


@dataclass(frozen=True, slots=True)
class Chip:
    """A short colored label in an item's row, such as a ticket's status."""

    text: str
    tone: ChipTone = ChipTone.NEUTRAL

    def __post_init__(self) -> None:
        if not isinstance(self.text, str) or not self.text.strip():
            raise ValueError("A chip needs text.")
        try:
            object.__setattr__(self, "tone", ChipTone(self.tone))
        except ValueError:
            tones = ", ".join(tone.value for tone in ChipTone)
            raise ValueError(f"A chip's tone must be one of {tones}.") from None


MAX_CHIPS = 3  # Shown per row; further chips are kept but not drawn.


@dataclass(frozen=True, slots=True)
class PluginItem:
    """One searchable entry, such as a chat; the plugin decides what it shows and opens."""

    key: str  # Stable within the plugin: identifies the row across refreshes.
    name: str  # Matched against the typed words; shown after the plugin's label.
    target: str = ""  # What `Plugin.open` launches by default: a URI such as tg://… or a path.
    subtitle: str = ""  # Muted text beside the name.
    keywords: tuple[str, ...] = ()  # Further words that find the item, such as a username.
    icon: str = ""  # An image file, such as a cached avatar; empty uses initials or the plugin's.
    title: str = ""  # Shown instead of "<label>: <name>" when set.
    routes: tuple[str, ...] = ()  # Ids of the plugin's routes that list this item, if any.
    # What `open`, `preview` and `actions` need from the item, as JSON values; kept in
    # the item cache, never matched.
    data: Mapping[str, object] = field(default_factory=dict, compare=False)
    # Where the item lives, outermost first, such as ("Contoso", "Finance", "Q3"). Shown
    # instead of `subtitle`; a narrow row drops whole middle parts, never the first.
    breadcrumbs: tuple[str, ...] = ()
    # Short labels in the row before the location, such as a ticket's status. Shown,
    # never matched: put words users type into `keywords`.
    chips: tuple[Chip, ...] = ()
    # When the item last changed, such as a chat's last message, as a POSIX timestamp or
    # a datetime. Date filters (`date:week`, `after:`) and `sort:modified` use it; while
    # one is typed, items without it stay out of the results.
    modified: float | datetime | None = None

    def __post_init__(self) -> None:
        """Reject an item the launcher could not show, so a refresh fails, not a search."""
        if not isinstance(self.key, str) or not self.key:
            raise ValueError("Plugin items need a key.")
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("Plugin items need a name.")
        for field_name in ("target", "subtitle", "icon", "title"):
            if not isinstance(getattr(self, field_name), str):
                raise ValueError(f"A plugin item's {field_name} must be text.")
        keywords, routes = tuple(self.keywords), tuple(self.routes)
        breadcrumbs, chips = tuple(self.breadcrumbs), tuple(self.chips)
        if not all(isinstance(part, str) and part.strip() for part in breadcrumbs):
            raise ValueError("A plugin item's breadcrumbs must be non-empty text.")
        if not all(isinstance(chip, Chip) for chip in chips):
            raise ValueError("A plugin item's chips must be Chip values.")
        if not all(isinstance(keyword, str) for keyword in keywords):
            raise ValueError("A plugin item's keywords must be text.")
        if not all(isinstance(route, str) for route in routes):
            raise ValueError("A plugin item's routes must be route ids.")
        if not isinstance(self.data, Mapping) or not all(isinstance(key, str) for key in self.data):
            raise ValueError("A plugin item's data must map names to JSON values.")
        object.__setattr__(self, "keywords", keywords)
        object.__setattr__(self, "routes", routes)
        object.__setattr__(self, "breadcrumbs", breadcrumbs)
        object.__setattr__(self, "chips", chips)
        object.__setattr__(self, "modified", _timestamp(self.modified))


def _timestamp(modified: object) -> float | None:
    """`modified` as seconds since the epoch, the catalog's own measure of time."""
    if modified is None:
        return None
    if isinstance(modified, datetime):
        modified = modified.timestamp()
    if isinstance(modified, bool) or not isinstance(modified, int | float):
        raise ValueError("A plugin item's modified must be a timestamp or a datetime.")
    if not math.isfinite(modified):
        raise ValueError("A plugin item's modified must be a finite timestamp.")
    return float(modified)


@dataclass(frozen=True, slots=True)
class PluginPreview:
    """What the preview pane shows for one item: exactly one of its contents.

    `markdown` is rendered without the images it links to, `text` shown as it is.
    `file` names a local file or folder, previewed like a search result with its size
    and date; `image` names a picture file, such as one the plugin saved into its
    data folder, shown without them. `facts` is a muted line below, such as
    "3 unread  ·  12 members".
    """

    markdown: str = ""
    text: str = ""
    file: str = ""
    image: str = ""
    facts: str = ""

    def __post_init__(self) -> None:
        contents = (self.markdown, self.text, self.file, self.image)
        if not all(isinstance(value, str) for value in (*contents, self.facts)):
            raise ValueError("A preview's contents and facts must be text.")
        if sum(bool(value) for value in contents) != 1:
            raise ValueError("A preview needs exactly one of markdown, text, file or image.")


@dataclass(frozen=True, slots=True)
class Answer:
    """A plugin's answer to the typed text, shown above the results like a calculation."""

    result: str  # Shown after "=", and what Enter copies.
    detail: str = ""  # Muted beside it, never copied: what was converted, a rate's date.

    def __post_init__(self) -> None:
        if not isinstance(self.result, str) or not self.result.strip():
            raise ValueError("An answer needs a result.")
        if not isinstance(self.detail, str):
            raise ValueError("An answer's detail must be text.")


@dataclass(frozen=True, slots=True)
class PluginTip:
    """A row of the `?` help: an example, what it does, and the text choosing it types."""

    example: str  # Such as "5 km in mi".
    meaning: str  # Such as "Units; also 100 °F in C".
    insert: str = ""  # Typed when chosen; empty types the example itself.

    def __post_init__(self) -> None:
        if not all(isinstance(text, str) for text in (self.example, self.meaning, self.insert)):
            raise ValueError("A tip's example, meaning and insert must be text.")
        if not self.example.strip() or not self.meaning.strip():
            raise ValueError("A tip needs an example and its meaning.")


@dataclass(frozen=True, slots=True)
class PluginOption:
    """A setting of one plugin; its type is the type of `default`."""

    key: str
    label: str
    default: OptionValue
    description: str = ""
    bounds: tuple[int, int] | None = None  # For whole numbers.
    multiline: bool = False  # For text options: an editor that preserves line breaks.
    # Other words that find the option in Settings, also in other languages, such as
    # ("folder", "Ordner") for an option named Directory. They are never shown.
    search_words: tuple[str, ...] = ()

    def value(self, stored: object) -> OptionValue:
        """`stored` if it is valid for this option, else the default."""
        if type(stored) is not type(self.default):
            return self.default
        if self.bounds is not None and not self.bounds[0] <= stored <= self.bounds[1]:
            return self.default
        return stored


@dataclass(frozen=True, slots=True)
class PluginRoute:
    """Keywords that search only part of a plugin's items.

    A ticket plugin may list every ticket under `jira` and offer the route
    `PluginRoute("bugs", "Bugs only", ("bug",))`: `bug login` then searches only
    the items whose `routes` name `bugs`. The user may change its keywords.
    """

    id: str  # Stable: ties the user's keywords to the route. a-z, 0-9, _ and -.
    label: str  # Shown in Settings, such as "Bugs only".
    keywords: tuple[str, ...] = ()  # Suggested; the user's own replace them.
    description: str = ""


class Ask(Protocol):
    def __call__(self, title: str, text: str, *, secret: bool = False) -> str | None:
        """Ask the user for one line of text; None when they cancel."""


def no_questions(title: str, text: str, *, secret: bool = False) -> str | None:
    raise SetupRequired(f"{title}: open Settings › Plugins to continue.")


@dataclass(frozen=True, slots=True)
class Choice:
    """One row of a checklist a command shows, such as a chat that stays listed."""

    key: str  # Returned when the row is ticked; unique within the checklist.
    label: str
    detail: str = ""  # Muted text beside the label, such as "Group  ·  12 members".
    checked: bool = False  # Ticked when the checklist opens.

    def __post_init__(self) -> None:
        if not isinstance(self.key, str) or not self.key:
            raise ValueError("A choice needs a key.")
        if not isinstance(self.label, str) or not self.label.strip():
            raise ValueError("A choice needs a label.")
        if not isinstance(self.detail, str):
            raise ValueError("A choice's detail must be text.")


class Choose(Protocol):
    def __call__(self, title: str, text: str, choices: Sequence[Choice]) -> frozenset[str] | None:
        """Let the user tick rows; the keys of the ticked ones, None when they cancel."""


def no_choices(title: str, text: str, choices: Sequence[Choice]) -> frozenset[str] | None:
    raise SetupRequired(f"{title}: open Settings › Plugins to continue.")


class Form(Protocol):
    def __call__(
        self, title: str, text: str, fields: Sequence[PluginOption]
    ) -> dict[str, OptionValue] | None:
        """Let the user edit `fields`, each starting at its default, as on a settings card.

        The edited values by field key, validated like options; None when they cancel.
        """


def no_form(title: str, text: str, fields: Sequence[PluginOption]) -> dict[str, OptionValue] | None:
    raise SetupRequired(f"{title}: open Settings › Plugins to continue.")


@dataclass(frozen=True, slots=True)
class SearchRequest:
    """What `Plugin.search` is asked: the text typed behind the plugin's keyword."""

    text: str  # Trimmed, without the keyword; empty when only the keyword is typed.
    route: str = ""  # The id of the route whose keyword was typed; empty for the plugin's own.
    limit: int = 60  # The results show at most this many items.


@dataclass(frozen=True, slots=True)
class PluginContext:
    """What one plugin call receives. Calls run on a worker thread, never the GUI's."""

    data_dir: Path  # The plugin's own folder for caches, sessions and avatars; it exists.
    options: Mapping[str, OptionValue]  # Every `Plugin.options` key, validated.
    cancel: threading.Event = field(default_factory=threading.Event)
    # Only commands may show dialogs: a line of text, a checklist or a form of
    # fields. A background refresh raises SetupRequired instead.
    ask: Ask = no_questions
    choose: Choose = no_choices
    form: Form = no_form
    log: logging.Logger = field(default_factory=lambda: logging.getLogger("winlauncher.plugins"))
    # Read the current shared hint, including during a long refresh or retry loop.
    internet: Callable[[], InternetState] = InternetState


@dataclass(frozen=True, slots=True)
class PluginCommand:
    """A button on the plugin's settings card, such as Sign in.

    `run` gets a context that may show dialogs (`ask`, `choose`, `form`) and returns
    a message for the user. `shown` is optional: without it the button always
    shows, as before it existed; with it the card shows the button only while it
    returns True, such as Sign in while signed out and Sign out while signed in.
    """

    label: str
    run: Callable[[PluginContext], str | None]
    forgets_items: bool = False  # Such as Sign out: the listed items go, too.
    # Asked on the GUI thread when the card shows, after each of its commands and
    # each refresh: only look at quick things, such as whether a session file exists.
    shown: Callable[[PluginContext], bool] | None = None


# What this WinLauncher offers plugins, by name. A plugin that also runs on other
# versions asks before using something recent:
# `"action_icons" in getattr(api, "FEATURES", ())`; the set exists since 0.22.2.
# Names are never removed; docs/plugins.md tells since when each exists.
FEATURES: frozenset[str] = frozenset(
    {
        "literal_terms",
        "routes",
        "multiline_options",
        "internet",
        "breadcrumbs",
        "chips",
        "dialogs",
        "item_actions",
        "exclude",
        "answers",
        "tips",
        "previews",
        "action_icons",
        "live_search",
        "command_states",
        "search_words",
    }
)


@dataclass(frozen=True, slots=True)
class PluginAction:
    """An entry in the menu of one of the plugin's items, such as Copy username.

    `run(item, context)` runs on a worker, may show dialogs like a command does and
    returns a message for the user, or None to say nothing.
    """

    label: str
    run: Callable[[PluginItem, PluginContext], str | None]
    refreshes: bool = False  # The action changes what the plugin lists: refresh afterwards.
    # Beside the label: a WinLauncher line icon by name, such as "folder", or the full
    # path of an image file; anything else shows none.
    icon: str = ""


class Plugin:
    """Subclass this; WinLauncher creates one instance per plugin and process."""

    id: ClassVar[str] = ""  # Settings key and data folder name: a-z, 0-9, _ and -.
    label: ClassVar[str] = ""  # Shown before each item's name, as in "Telegram: Anna".
    description: ClassVar[str] = ""
    # Typed first, a keyword puts this plugin's items on top: "tg anna". All of them
    # work alike, so a plugin may suggest synonyms; the user may change them.
    keywords: ClassVar[tuple[str, ...]] = ()
    keyword: ClassVar[str] = ""  # A single keyword, as older plugins declare it.
    routes: ClassVar[tuple[PluginRoute, ...]] = ()  # Keywords for parts of the items.
    refresh_minutes: ClassVar[int] = 15
    icon: ClassVar[str] = ""  # Image file for items without an icon of their own.
    round_icons: ClassVar[bool] = False  # Avatars: crop icons to circles, initials without one.
    # Regular expressions for typed terms that name one of this plugin's items, such
    # as (r"TKT-\w*",) for ticket keys. A term a pattern describes entirely is
    # matched in one piece instead of loosely; terms with a digit in them already
    # are. Case is ignored, and the other terms of the same query stay loose.
    literal_terms: ClassVar[tuple[str, ...]] = ()
    options: ClassVar[tuple[PluginOption, ...]] = ()
    # True: typing the plugin's keyword asks `search` for its items, live, such as a
    # full-text index or a server's own search. Ordinary searches never ask it, and
    # the results then hold only its items, without files.
    live_search: ClassVar[bool] = False
    search_timeout_ms: ClassVar[int] = 5000  # A search taking longer is cancelled.

    @classmethod
    def suggested_keywords(cls) -> tuple[str, ...]:
        """The keywords the plugin suggests, whichever way it declared them."""
        return cls.keywords or ((cls.keyword,) if cls.keyword else ())

    def refresh(self, context: PluginContext) -> Iterable[PluginItem]:
        """Every item, most relevant (such as most recently used) first.

        Runs on a worker thread at the configured interval; it may take seconds.
        Raise PluginError with a message for the user when it fails.
        """
        raise NotImplementedError

    def search(self, request: SearchRequest, context: PluginContext) -> Iterable[PluginItem]:
        """The items for the text typed behind the keyword, best first.

        Asked only with `live_search` set, a moment after typing pauses, on a worker
        of its own and while a refresh may be running, so it must be thread-safe.
        It may ask the network; stop when `context.cancel` is set, because the user
        typed on or `search_timeout_ms` passed. Raise PluginError with a message to
        show it instead of results.
        """
        return ()

    def open(self, item: PluginItem, context: PluginContext) -> None:
        """Open `item`; by default its target, like a double-click in Explorer would."""
        open_target(item.target)

    def preview(self, item: PluginItem, context: PluginContext) -> PluginPreview | None:
        """What the preview pane (Alt+P) shows for `item`; None shows that there is none.

        Asked once the selection rests on the item, on a preview worker of its own
        and while a refresh may be running, so it must be thread-safe. It may read
        files or ask the network, but should answer within a second and stop when
        `context.cancel` is set: the selection then moved on. Raise PluginError
        with a message to show it in the pane instead. By default a target that
        is a local path previews that file or folder.
        """
        return PluginPreview(file=item.target) if is_local_path(item.target) else None

    def commands(self) -> tuple[PluginCommand, ...]:
        """Buttons for the settings card, such as Sign in and Sign out."""
        return ()

    def actions(self, item: PluginItem) -> tuple[PluginAction, ...]:
        """Further entries for `item`'s menu. Called on the GUI thread when the menu
        opens, so it must only look at `item`, never at files or the network."""
        return ()

    def exclude(self, item: PluginItem, context: PluginContext) -> bool:
        """Leave `item` out of the list for good; the menu offers Exclude… when defined.

        The plugin decides what goes: the item alone, or, asked in a dialog, more
        of it, such as its folder or every item of its project. Returns whether
        anything was excluded, False when the user cancelled. WinLauncher then
        drops `item` from the results at once and refreshes the plugin.
        """
        raise NotImplementedError

    def answer(self, text: str, context: PluginContext) -> Answer | None:
        """Answer the typed text itself, such as `5 km in mi`; None for anything else.

        Asked a moment after typing pauses, on a worker of its own and while a
        refresh may be running, so it must be quick and thread-safe: no network,
        nothing a refresh could not have prepared. Only answer text whose whole
        shape you recognize, so ordinary searches stay searches.
        """
        return None

    def tips(self, context: PluginContext) -> tuple[PluginTip, ...]:
        """Rows for the `?` help, such as the questions `answer` understands.

        Asked when the help is shown, on a search worker: only look at the options.
        """
        return ()

    @classmethod
    def lists(cls) -> bool:
        """Whether the plugin defines `refresh`, so its items are listed at intervals.

        A plugin with `live_search` may list nothing and only search.
        """
        return cls.refresh is not Plugin.refresh

    @classmethod
    def answers(cls) -> bool:
        """Whether the plugin defines `answer`, so the typed text is offered to it."""
        return cls.answer is not Plugin.answer

    @classmethod
    def can_exclude(cls) -> bool:
        """Whether the plugin defines `exclude`, so its items offer Exclude…."""
        return cls.exclude is not Plugin.exclude


def is_local_path(target: str) -> bool:
    """Whether `target` is an absolute Windows path, on a drive or a UNC share.

    URIs such as `tg://…`, `mailto:…` or `https://…` are not, nor are relative paths.
    """
    path = PureWindowsPath(target)
    return bool(target) and bool(path.drive) and bool(path.root)


def open_target(target: str) -> None:
    """Hand a URI or path to the program Windows registered for it."""
    if not target:
        raise PluginError("This item has nothing to open.")
    if os.name != "nt":
        raise PluginError("Opening plugin items needs Windows.")
    try:
        os.startfile(target)  # noqa: S606 - the plugin chose the target.
    except OSError as exc:
        raise PluginError(f"Windows could not open {target}: {exc.strerror or exc}") from exc
