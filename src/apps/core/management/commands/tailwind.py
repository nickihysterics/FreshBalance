# ruff: noqa: I001
from __future__ import annotations

import hashlib
import subprocess
import time
from pathlib import Path

import django_tailwind_cli.management.commands.tailwind as upstream
import typer
from django.conf import settings
from django_tailwind_cli.config import CSSEntry, Config, get_config
from django_tailwind_cli.management.commands.tailwind import *  # noqa: F401,F403

WATCHED_SUFFIXES = {
    ".css",
    ".html",
    ".js",
    ".jsx",
    ".md",
    ".py",
    ".ts",
    ".tsx",
    ".txt",
}

_ORIGINAL_EXECUTE_TAILWIND_COMMAND = upstream._execute_tailwind_command
_ORIGINAL_SHOULD_REBUILD_CSS = upstream._should_rebuild_css


def _tailwind_watch_roots(base_dir: Path) -> tuple[Path, ...]:
    base_dir = base_dir.resolve()
    return (
        base_dir / "assets",
        base_dir / "src",
        base_dir / "templates",
    )


def _iter_tailwind_source_files(base_dir: Path, entry: CSSEntry) -> list[Path]:
    base_dir = base_dir.resolve()
    files: set[Path] = set()
    dist_css = entry.dist_css.resolve()

    if entry.src_css.exists():
        files.add(entry.src_css.resolve())

    for root in _tailwind_watch_roots(base_dir):
        if not root.exists():
            continue

        for path in root.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in WATCHED_SUFFIXES:
                continue

            resolved = path.resolve()
            if resolved == dist_css:
                continue

            files.add(resolved)

    return sorted(files)


def _get_tailwind_entry(src_css: Path, dist_css: Path) -> CSSEntry | None:
    for entry in get_config().css_entries:
        if entry.src_css == src_css and entry.dist_css == dist_css:
            return entry
    return None


def _get_tailwind_entry_from_command(cmd: list[str]) -> CSSEntry | None:
    input_path: Path | None = None
    output_path: Path | None = None

    for index, part in enumerate(cmd):
        if part == "--input" and index + 1 < len(cmd):
            input_path = Path(cmd[index + 1])
        if part == "--output" and index + 1 < len(cmd):
            output_path = Path(cmd[index + 1])

    if input_path is None or output_path is None:
        return None

    return _get_tailwind_entry(input_path, output_path)


def _tailwind_fingerprint_path(base_dir: Path, entry: CSSEntry) -> Path:
    base_dir = base_dir.resolve()
    return base_dir / ".django_tailwind_cli" / "fingerprints" / f"{entry.name}.sha256"


def _calculate_source_fingerprint(base_dir: Path, entry: CSSEntry) -> str:
    base_dir = base_dir.resolve()
    digest = hashlib.sha256()

    for path in _iter_tailwind_source_files(base_dir, entry):
        relative_path = path.relative_to(base_dir).as_posix()
        digest.update(relative_path.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")

    return digest.hexdigest()


def _write_source_fingerprint(base_dir: Path, entry: CSSEntry) -> None:
    fingerprint_path = _tailwind_fingerprint_path(base_dir, entry)
    fingerprint_path.parent.mkdir(parents=True, exist_ok=True)
    fingerprint_path.write_text(_calculate_source_fingerprint(base_dir, entry))


def _should_rebuild_entry(base_dir: Path, entry: CSSEntry) -> bool:
    if not entry.src_css.exists() or not entry.dist_css.exists():
        return True

    fingerprint_path = _tailwind_fingerprint_path(base_dir, entry)
    if not fingerprint_path.exists():
        return True

    try:
        current_fingerprint = _calculate_source_fingerprint(base_dir, entry)
        saved_fingerprint = fingerprint_path.read_text().strip()
    except OSError:
        return True

    return current_fingerprint != saved_fingerprint


def _snapshot_tailwind_sources(base_dir: Path, entries: list[CSSEntry]) -> dict[str, int]:
    snapshot: dict[str, int] = {}

    for entry in entries:
        for path in _iter_tailwind_source_files(base_dir, entry):
            try:
                snapshot[str(path)] = path.stat().st_mtime_ns
            except OSError:
                snapshot[str(path)] = -1

    return snapshot


def _watch_build_cmd(config: Config, entry: CSSEntry) -> list[str]:
    return [
        str(config.cli_path),
        "--input",
        str(entry.src_css),
        "--output",
        str(entry.dist_css),
    ]


def _run_watch_rebuild(config: Config, *, verbose: bool) -> None:
    base_dir = Path(settings.BASE_DIR)

    for entry in config.css_entries:
        cmd = _watch_build_cmd(config, entry)

        if verbose:
            typer.secho(f"Rebuilding [{entry.name}] from {entry.src_css} -> {entry.dist_css}", fg=typer.colors.CYAN)

        result = subprocess.run(
            cmd,
            cwd=settings.BASE_DIR,
            check=True,
            capture_output=True,
            text=True,
        )

        if verbose and result.stdout:
            typer.echo(result.stdout)

        if verbose and result.stderr:
            typer.echo(result.stderr, err=True)

        _write_source_fingerprint(base_dir, entry)


def _patched_get_watch_cmd(self: Config, entry: CSSEntry) -> list[str]:
    watch_mode = str(getattr(settings, "TAILWIND_CLI_WATCH_MODE", "")).strip()
    watch_arg = "--watch" if not watch_mode else f"--watch={watch_mode}"
    return [
        str(self.cli_path),
        "--input",
        str(entry.src_css),
        "--output",
        str(entry.dist_css),
        watch_arg,
    ]


def _patched_should_rebuild_css(src_css: Path, dist_css: Path) -> bool:
    entry = _get_tailwind_entry(src_css, dist_css)
    if entry is None:
        return _ORIGINAL_SHOULD_REBUILD_CSS(src_css, dist_css)

    return _should_rebuild_entry(Path(settings.BASE_DIR), entry)


def _patched_execute_tailwind_command(
    cmd: list[str],
    *,
    success_message: str,
    error_message: str,
    capture_output: bool = True,
    verbose: bool = False,
) -> None:
    if not any(str(part).startswith("--watch") for part in cmd):
        _ORIGINAL_EXECUTE_TAILWIND_COMMAND(
            cmd,
            success_message=success_message,
            error_message=error_message,
            capture_output=capture_output,
            verbose=verbose,
        )
        entry = _get_tailwind_entry_from_command(cmd)
        if entry is not None:
            _write_source_fingerprint(Path(settings.BASE_DIR), entry)
        return

    config = get_config()
    base_dir = Path(settings.BASE_DIR)
    poll_interval = float(getattr(settings, "TAILWIND_CLI_POLL_INTERVAL", 1.0))

    if verbose:
        typer.secho("Using polling-based Tailwind watch mode.", fg=typer.colors.CYAN)
        typer.secho(f"   • Poll interval: {poll_interval:.1f}s", fg=typer.colors.BLUE)
        typer.secho(f"   • Working directory: {base_dir}", fg=typer.colors.BLUE)

    try:
        _run_watch_rebuild(config, verbose=verbose)
        typer.secho("Initial Tailwind build completed.", fg=typer.colors.GREEN)

        snapshot = _snapshot_tailwind_sources(base_dir, config.css_entries)
        typer.secho("Watching Tailwind sources for changes.", fg=typer.colors.GREEN)

        while True:
            time.sleep(poll_interval)
            current_snapshot = _snapshot_tailwind_sources(base_dir, config.css_entries)

            if current_snapshot == snapshot:
                continue

            snapshot = current_snapshot
            _run_watch_rebuild(config, verbose=verbose)
            typer.secho("Tailwind CSS rebuilt after source changes.", fg=typer.colors.GREEN)
    except KeyboardInterrupt:
        typer.secho(success_message, fg=typer.colors.RED)
    except subprocess.CalledProcessError as exc:
        if verbose:
            if exc.stdout:
                typer.echo(exc.stdout)
            if exc.stderr:
                typer.echo(exc.stderr, err=True)
        raise


Config.get_watch_cmd = _patched_get_watch_cmd
upstream._should_rebuild_css = _patched_should_rebuild_css
upstream._execute_tailwind_command = _patched_execute_tailwind_command
