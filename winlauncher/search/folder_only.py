"""Searches that see one folder's own entries but nothing in its subfolders.

A folder the user names is read live where the catalog cannot answer for it, so it
shows its entries even if it is excluded. Matches from its subfolders come from the
catalog alone. The bar says when there cannot be any.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from winlauncher.catalog.exclusions import ExclusionPolicy
from winlauncher.catalog.store import CatalogStore


class FolderOnlyReason(Enum):
    """Why a search leaves out the subfolders of its folder."""

    EXCLUDED = "excluded"  # Exclusions keep the folder's contents out of the catalog.
    NOT_INDEXED = "not indexed"  # Outside the search folders, or deeper than they go.
    TYPED_PATH = "typed path"  # Direct navigation never searches subfolders, `in:` does.


@dataclass(frozen=True, slots=True)
class FolderOnly:
    """A search that only sees the direct entries of `folder`."""

    folder: Path
    reason: FolderOnlyReason

    @property
    def excluded(self) -> bool:
        return self.reason is FolderOnlyReason.EXCLUDED


def folder_only(
    folder: Path, exclusions: ExclusionPolicy, store: CatalogStore, *, typed_path: bool = False
) -> FolderOnly | None:
    """Why a search in `folder` leaves out its subfolders, or None if it includes them.

    Probes marker files, so it runs on a worker, once the drive is known to answer.
    """
    if not exclusions.allows_contents(folder):
        return FolderOnly(folder, FolderOnlyReason.EXCLUDED)
    if not store.has_entries_within(folder):
        return FolderOnly(folder, FolderOnlyReason.NOT_INDEXED)
    return FolderOnly(folder, FolderOnlyReason.TYPED_PATH) if typed_path else None
