"""Run local checks, reusing successful Rust checks without storing debug builds."""

from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CRATES = ("native", "loader")
QUICK_TESTS = (
    "test_checks",
    "test_business_rules",
    "test_catalog_repairs",
    "test_calculator",
    "test_query",
    "test_settings_transfer",
    "test_plugin_ranking",
    "test_releases",
)


def rust_fingerprint(crate: str) -> str:
    """Hash source paths and contents, including build scripts and locked dependencies."""
    root = ROOT / crate
    files = [root / "Cargo.toml", root / "Cargo.lock", *root.glob("*.rs"), *root.glob("*.rc")]
    for directory in ("src", "tests", "benches", "examples", ".cargo"):
        files.extend(path for path in (root / directory).rglob("*") if path.is_file())
    digest = hashlib.sha256()
    for path in sorted(files):
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def check_rust(crate: str, *, force: bool) -> None:
    """Only a successful check of these exact inputs can skip the next build."""
    stamp = ROOT / ".runtime" / f"{crate}-checks.sha256"
    fingerprint = rust_fingerprint(crate)
    if not force and stamp.is_file() and stamp.read_bytes() == fingerprint.encode():
        print(
            f"{crate}: unchanged since the last successful Rust checks, skipping Cargo.", flush=True
        )
        return
    stamp.unlink(missing_ok=True)
    manifest = str(ROOT / crate / "Cargo.toml")
    target = str(ROOT / crate / "target")
    subprocess.run(["cargo", "fmt", "--manifest-path", manifest, "--check"], cwd=ROOT, check=True)
    for action in ("test", "clippy"):
        command = ["cargo", action, "--manifest-path", manifest, "--locked", "--target-dir", target]
        if action == "clippy":
            command += ["--all-targets", "--", "-D", "warnings"]
        subprocess.run(command, cwd=ROOT, check=True)
    stamp.parent.mkdir(exist_ok=True)
    stamp.write_bytes(fingerprint.encode())


def run_tests(engine: str, patterns: tuple[str, ...] = ()) -> None:
    print(f"Running unittest with {engine} search", flush=True)
    command = [sys.executable, "-m", "unittest", "discover", "-s", "tests"]
    if sys.version_info >= (3, 12):
        command += ["--durations", "5"]
    for pattern in patterns:
        command += ["-k", pattern]
    subprocess.run(
        command, cwd=ROOT, env={**os.environ, "WINLAUNCHER_SEARCH_ENGINE": engine}, check=True
    )


def main(argv: list[str] | None = None) -> int:
    """Stop on the first failure; cleanup runs on success, failure and Ctrl+C."""
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--full", action="store_true", help="Force both Rust checks and both complete engine suites"
    )
    modes.add_argument(
        "--quick",
        action="store_true",
        help="Run core tests with the installed engine, without compiling Rust",
    )
    modes.add_argument(
        "-k", action="append", help="Run matching unittest names only, without compiling Rust"
    )
    args = parser.parse_args(argv)
    started = time.monotonic()
    result = 0
    try:
        for action in ("check", "format"):
            command = [sys.executable, "-m", "ruff", action]
            if action == "format":
                command.append("--check")
            subprocess.run(
                command + ["winlauncher", "tests", "tools", "native/tools"], cwd=ROOT, check=True
            )
        subprocess.run([sys.executable, "tools/build_loader.py", "--check"], cwd=ROOT, check=True)
        if args.quick or args.k:
            run_tests("auto", tuple(args.k or QUICK_TESTS))
        else:
            for crate in CRATES:
                check_rust(crate, force=args.full)
            if args.full:
                run_tests("python")
                run_tests("native")
            else:
                run_tests("auto")
    except subprocess.CalledProcessError as exc:
        result = exc.returncode
    finally:
        for crate in CRATES:
            target = ROOT / crate / "target"
            if not (target / "debug").exists():
                continue
            cleanup = subprocess.run(
                [
                    "cargo",
                    "clean",
                    "--manifest-path",
                    str(ROOT / crate / "Cargo.toml"),
                    "--target-dir",
                    str(target),
                    "--profile",
                    "dev",
                ],
                cwd=ROOT,
                check=False,
            )
            result = result or cleanup.returncode
    print(f"Local checks finished in {time.monotonic() - started:.1f} s", flush=True)
    return result


if __name__ == "__main__":
    raise SystemExit(main())
