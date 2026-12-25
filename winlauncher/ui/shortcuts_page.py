"""The Shortcuts page of Settings: everything WinLauncher does from the keyboard."""

from __future__ import annotations

from PySide6.QtWidgets import QWidget

from winlauncher.ui.widgets import Card, key_caps, section_title

# (What it does, keys); each key is drawn as a key cap, alternatives separated by "or".
SHORTCUTS = (
    (
        "Search bar",
        (
            ("Open the search bar", ("Ctrl", "Ctrl"), ("Ctrl", "Alt", "Space")),
            ("Open the selected result", ("Enter",)),
            ("Open result 1 to 9", ("Ctrl", "1…9")),
            ("Show it in its folder", ("Ctrl", "Enter")),
            ("Search inside the selected folder", ("Tab",)),
            ("Search in the parent folder", ("Shift", "Tab")),
            ("Search everywhere again, from the empty field", ("Backspace",)),
            ("Run the app as administrator", ("Ctrl", "Shift", "Enter")),
            (
                "Run an assigned file or folder command",
                ("Ctrl", "Shift", "Enter"),
                ("Ctrl", "Alt", "Enter"),
            ),
            (
                "Run the command assigned to Alt",
                ("Alt", "Enter"),
                ("Ctrl", "Alt", "1…9"),
            ),
            ("Copy or cut the file for Explorer", ("Ctrl", "C"), ("Ctrl", "X")),
            ("Copy its path", ("Ctrl", "Shift", "C")),
            ("Add or remove a favorite", ("Ctrl", "D")),
            ("Preview the selected file, if turned on", ("Alt", "P"), ("F3",)),
            ("Only files, folders or apps", ("Alt", "1…3")),
            ("All kinds again", ("Alt", "0")),
            ("More actions for the result", ("Shift", "F10")),
            ("Windows' own menu for the result", ("Shift", "Right-click")),
            ("Select the search text", ("Ctrl", "L")),
            ("Keep the bar open", ("Ctrl", "P")),
            ("Settings", ("Ctrl", ",")),
            ("Close the bar", ("Esc",)),
        ),
    ),
    (
        "Explorer and dialogs",
        (
            ("Search the open Explorer folder", ("Type",)),
            ("Jump a dialog to the Explorer folder", ("Ctrl", "G")),
            ("Give typed text back to the dialog", ("Esc",)),
        ),
    ),
)


def shortcuts_page() -> list[QWidget]:
    sections: list[QWidget] = []
    for title, rows in SHORTCUTS:
        card = Card()
        for action, *combinations in rows:
            card.add_row(action, "", key_caps(*combinations))
        sections += [section_title(title), card]
    return sections
