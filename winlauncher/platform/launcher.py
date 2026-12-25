"""Install the branded Python host and keep application starts separate from pip.

The prebuilt executable is independent of the app version. Its installed copy is
never modified: `winlauncher.cfg` beside it holds this installation's paths, so it
also works on PATH. An executable rewritten on every computer is a new, unknown
program each time, which virus scanners have quarantined as a suspected trojan.
"""

from __future__ import annotations

import filecmp
import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

PACKAGE_PARENT = Path(__file__).resolve().parents[2]
HOST_NAME = "winlauncher.exe"
CONFIGURATION_SUFFIX = ".cfg"
HOST_SIGNATURE = "bjspi.WinLauncher.Host.1"
TEMPLATE = Path(__file__).with_name("bin") / "winlauncher-host.exe"
RT_RCDATA = 10
LOAD_LIBRARY_AS_DATAFILE = 0x2
RESOURCE_NOT_FOUND = {1812, 1813, 1814, 1815}
ERROR_BAD_EXE_FORMAT = 193
EMBEDDED_PATHS = ("PYTHON_EXECUTABLE", "PYTHON_LIBRARY", "PYTHON_PACKAGE")
ENVIRONMENT_BROADCAST_TIMEOUT_MS = 2000
NO_CONSOLE = getattr(subprocess, "CREATE_NO_WINDOW", 0)
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class HostRuntime:
    """The paths a host needs to start this installation."""

    python: Path
    library: Path
    package: Path

    def configuration(self) -> str:
        return (
            "# Written by WinLauncher: where winlauncher.exe finds Python and the application.\n"
            f"python = {self.python}\n"
            f"library = {self.library}\n"
            f"package = {self.package}\n"
        )

    @classmethod
    def from_configuration(cls, text: str) -> HostRuntime | None:
        """Read what `configuration` wrote; an incomplete file returns None."""
        pairs = (line.partition("=") for line in text.splitlines())
        values = {name.strip(): value.strip() for name, _, value in pairs}
        try:
            return cls(Path(values["python"]), Path(values["library"]), Path(values["package"]))
        except KeyError:
            return None


def bin_directory() -> Path:
    """Use the same user command folder as pipx, uv and the neighboring apps."""
    configured = os.environ.get("XDG_BIN_HOME")
    return Path(configured).expanduser().resolve() if configured else Path.home() / ".local" / "bin"


def windowless_python() -> Path:
    """The real interpreter stays available for package tools and subprocesses."""
    python = Path(sys.executable)
    windowless = python.with_name("pythonw.exe")
    return windowless if windowless.is_file() else python


def _runtime() -> HostRuntime:
    library_name = sysconfig.get_config_var("LDLIBRARY") or (
        f"python{sys.version_info.major}{sys.version_info.minor}.dll"
    )
    library = Path(sys.base_prefix) / library_name
    if not library.is_file():
        raise OSError(f"Python's shared library is missing: {library}")
    manifest = json.loads(TEMPLATE.with_suffix(".json").read_text(encoding="utf-8"))
    if hashlib.sha256(TEMPLATE.read_bytes()).hexdigest() != manifest["binary"]:
        raise OSError("The WinLauncher host template failed its integrity check.")
    return HostRuntime(windowless_python(), library, PACKAGE_PARENT)


def configuration_path(host: Path) -> Path:
    return host.with_suffix(CONFIGURATION_SUFFIX)


def read_host(path: Path) -> HostRuntime | None:
    """The installation a host starts; None for a foreign or an unconfigured executable."""
    resources = _host_resources(path)
    if resources is None:
        return None
    if resources:
        return HostRuntime(*(Path(resources[name]) for name in EMBEDDED_PATHS))
    try:
        return HostRuntime.from_configuration(configuration_path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, UnicodeDecodeError):
        return None


def _host_resources(path: Path) -> dict[str, str] | None:
    """The paths embedded in a host up to WinLauncher 0.28, empty for a current one.

    Inspects the file without executing it; None means it is no WinLauncher host.
    """
    import pywintypes
    import win32api

    if not path.is_file():
        return None
    module = None
    try:
        module = win32api.LoadLibraryEx(str(path), 0, LOAD_LIBRARY_AS_DATAFILE)

        def text(name: str) -> str:
            return win32api.LoadResource(module, RT_RCDATA, name).decode("utf-16-le").rstrip("\0")

        if text("WINLAUNCHER_HOST") != HOST_SIGNATURE:
            return None
        embedded = win32api.EnumResourceNames(module, RT_RCDATA)
        return {name: text(name) for name in EMBEDDED_PATHS if name in embedded}
    except pywintypes.error as exc:
        if exc.winerror in RESOURCE_NOT_FOUND or exc.winerror == ERROR_BAD_EXE_FORMAT:
            return None
        raise OSError(f"Cannot inspect the WinLauncher host: {exc.strerror}") from exc
    except UnicodeError:
        return None
    finally:
        if module is not None:
            win32api.FreeLibrary(module)


def _belongs_here(runtime: HostRuntime) -> bool:
    return runtime.package == PACKAGE_PARENT


def _check_replaceable(target: Path) -> None:
    """Raise FileExistsError when the command belongs to something else."""
    existing = read_host(target)
    if existing is not None:
        if not _belongs_here(existing):
            raise FileExistsError(f"Another WinLauncher installation owns {target}")
    elif target.exists() and _host_resources(target) is None:
        _check_old_entry_point(target)


def _check_old_entry_point(path: Path) -> None:
    """Allow replacing a pip/pipx shim of WinLauncher from this or a removed environment.

    A shim of another environment that still exists is a separate installation:
    it stays, and the error says which one, so the user can remove it.
    """
    try:
        with zipfile.ZipFile(path) as archive:
            script = archive.read("__main__.py")
            archive_start = min(info.header_offset for info in archive.infolist())
        data = path.read_bytes()
    except (OSError, KeyError, ValueError, zipfile.BadZipFile):
        script = b""
    if b"from winlauncher.__main__ import main" not in script:
        raise FileExistsError(f"Refusing to replace an unrelated command: {path}")
    if str(Path(sys.executable).parent).encode("utf-8") in data:
        return
    interpreter = _shebang_interpreter(data, archive_start)
    if interpreter is not None and not interpreter.exists():
        return  # Its environment was removed, for example by deleting a pipx venv.
    raise FileExistsError(
        f"{path} starts WinLauncher from another Python environment "
        f"({interpreter or 'unknown interpreter'}). Uninstall that copy, for example with "
        "`pipx uninstall winlauncher`, or delete the file; the next start installs this one."
    )


def _shebang_interpreter(data: bytes, archive_start: int) -> Path | None:
    """The `#!` line pip and pipx write between their launcher and the zipped script."""
    start = data.rfind(b"#!", 0, archive_start)
    if start < 0:
        return None
    line = data[start + 2 : archive_start].splitlines()[0].strip().strip(b'"')
    try:
        return Path(line.decode("utf-8")) if line else None
    except UnicodeDecodeError:
        return None


def write_host(target: Path, runtime: HostRuntime) -> None:
    """Configure the host, then replace its executable unless it is the shipped one.

    In this order an interruption leaves a working host: an older executable
    ignores the configuration, a current one finds it complete.
    """
    with tempfile.TemporaryDirectory(prefix="winlauncher-host-", dir=target.parent) as directory:
        staged = Path(directory) / target.name
        configuration = configuration_path(staged)
        configuration.write_text(runtime.configuration(), encoding="utf-8")
        configuration.replace(configuration_path(target))
        if not _is_shipped(target):
            shutil.copyfile(TEMPLATE, staged)
            _publish(staged, target)


def _is_shipped(host: Path) -> bool:
    return host.is_file() and filecmp.cmp(TEMPLATE, host, shallow=False)


def _publish(temporary: Path, target: Path) -> None:
    """Windows permits renaming a running host, but not overwriting its image."""
    try:
        os.replace(temporary, target)
    except PermissionError:
        digest = hashlib.sha256(target.read_bytes()).hexdigest()[:16]
        previous = target.with_name(f"winlauncher-{digest}.old.exe")
        target.replace(previous)
        try:
            temporary.replace(target)
        except OSError:
            previous.replace(target)
            raise


def _clean_previous(folder: Path) -> None:
    """Remove images `_publish` renamed aside, once nothing runs them anymore."""
    for path in folder.glob("winlauncher-*.old.exe"):
        try:
            if _host_resources(path) is not None:
                path.unlink()
        except OSError:
            pass  # A previous process may still be finishing its shutdown.


def install_launcher() -> Path | None:
    """Install or refresh only our host; other apps and installations stay untouched."""
    if os.name != "nt" or sysconfig.get_platform() != "win-amd64":
        return None
    if not TEMPLATE.is_file():
        logger.warning("The WinLauncher host template is missing; using Python")
        return None
    runtime = _runtime()
    target = bin_directory() / HOST_NAME
    _check_replaceable(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    if read_host(target) != runtime or not _is_shipped(target):
        write_host(target, runtime)
        logger.info("Installed WinLauncher host: %s", target)
    _clean_previous(target.parent)
    _add_to_user_path(target.parent)
    return target


def _add_to_user_path(folder: Path) -> None:
    """Preserve PATH entries and their registry type; new terminals discover the host."""
    import winreg

    canonical = os.path.normcase(str(folder.resolve()))

    def contains(value: str) -> bool:
        return any(
            os.path.normcase(os.path.normpath(os.path.expandvars(entry))) == canonical
            for entry in value.split(os.pathsep)
            if entry
        )

    changed = False
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
        try:
            value, kind = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            value, kind = "", winreg.REG_EXPAND_SZ
        if not contains(value):
            value = str(folder) + (os.pathsep + value if value else "")
            winreg.SetValueEx(key, "Path", 0, kind, value)
            changed = True
    current = os.environ.get("PATH", "")
    if not contains(current):
        os.environ["PATH"] = str(folder) + os.pathsep + current
    if changed:
        import pywintypes
        import win32con
        import win32gui

        try:
            win32gui.SendMessageTimeout(
                win32con.HWND_BROADCAST,
                win32con.WM_SETTINGCHANGE,
                0,
                "Environment",
                win32con.SMTO_ABORTIFHUNG,
                ENVIRONMENT_BROADCAST_TIMEOUT_MS,
            )
        except pywintypes.error:
            logger.warning(
                "PATH was saved, but Windows could not announce the change", exc_info=True
            )


def application_command(arguments: Sequence[str]) -> list[str]:
    """Application launches use the host; Python tooling keeps sys.executable."""
    if os.name == "nt":
        host = bin_directory() / HOST_NAME
        runtime = read_host(host)
        if runtime is not None and _belongs_here(runtime):
            return [str(host), *arguments]
    return [str(windowless_python()), "-m", "winlauncher", *arguments]


def running_in_host(host: Path) -> bool:
    import win32api

    return Path(win32api.GetModuleFileName(0)).resolve() == host.resolve()
