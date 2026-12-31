"""Folder searches for whose subfolders the catalog has no answer.

A folder the user names is read live where the catalog cannot answer for it, so it
shows its entries even if it is excluded. Its subfolders are then either left out,
which the bar says, or read on demand (`search/on_demand.py`).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from winlauncher.catalog.exclusions import ExclusionPolicy
from winlauncher.catalog.store import CatalogStore


class FolderOnlyReason(Enum):
    """Why the catalog adds nothing from the subfolders of the searched folder."""

    EXCLUDED = "excluded"  # Exclusions keep the folder's contents out of the catalog.
    NOT_INDEXED = "not indexed"  # Outside the search folders, or deeper than they go.
    TYPED_PATH = "typed path"  # Direct navigation never searches subfolders, `in:` does.


@dataclass(frozen=True, slots=True)
class FolderOnly:
    """The catalog adds nothing to the direct entries of `folder`."""

    folder: Path
    reason: FolderOnlyReason

    @property
    def excluded(self) -> bool:
        return self.reason is FolderOnlyReason.EXCLUDED


def folder_only(
    folder: Path, exclusions: ExclusionPolicy, store: CatalogStore, *, typed_path: bool = False
) -> FolderOnly | None:
    """Why the catalog adds nothing from the subfolders of `folder`, or None if it does.

    Probes marker files, so it runs on a worker, once the drive is known to answer.
    """
    if not exclusions.allows_contents(folder):
        return FolderOnly(folder, FolderOnlyReason.EXCLUDED)
    if not store.has_entries_within(folder):
        return FolderOnly(folder, FolderOnlyReason.NOT_INDEXED)
    return FolderOnly(folder, FolderOnlyReason.TYPED_PATH) if typed_path else None
