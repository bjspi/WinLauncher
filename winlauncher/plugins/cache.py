"""Storage of a plugin's most recent successful listing."""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from pathlib import Path

from winlauncher.atomic import write_text
from winlauncher.plugins.api import Chip, PluginItem

MAX_ITEMS = 5000  # Per plugin, to bound work on each keystroke.
CACHE_FILE = "items.json"
logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CachedItems:
    items: tuple[PluginItem, ...]
    refreshed: float
    version: str


def load(folder: Path) -> CachedItems | None:
    try:
        data = json.loads((folder / CACHE_FILE).read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise ValueError("Expected an object with a list of items")
        items = tuple(_item_from_json(value) for value in data["items"][:MAX_ITEMS])
        return CachedItems(items, float(data["refreshed"]), str(data.get("version", "")))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
        logger.warning("Cached items of plugin %s ignored: %s", folder.name, exc)
        return None


def save(folder: Path, listing: CachedItems) -> None:
    try:
        write_text(folder / CACHE_FILE, json.dumps(asdict(listing), ensure_ascii=False))
    except (OSError, TypeError, ValueError) as exc:
        logger.warning("Items of plugin %s not cached: %s", folder.name, exc)


def forget(folder: Path) -> None:
    (folder / CACHE_FILE).unlink(missing_ok=True)


def _item_from_json(value: object) -> PluginItem:
    if not isinstance(value, dict):
        raise ValueError("cached item is no object")
    values = dict(value)
    values["keywords"] = tuple(values.get("keywords", ()))
    values["routes"] = tuple(values.get("routes", ()))
    values["chips"] = tuple(Chip(**chip) for chip in values.get("chips", ()))
    return PluginItem(**values)
