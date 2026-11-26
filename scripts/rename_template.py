#!/usr/bin/env python3
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

PLACEHOLDER_PROJECT = "template_project"
PLACEHOLDER_PROJECT_SLUG = "template-project"
PLACEHOLDER_PROJECT_TITLE = "TemplateProject"
PLACEHOLDER_PROJECT_DISPLAY = "Template Project"

PLACEHOLDER_APP = "mainapp"
PLACEHOLDER_APP_TITLE = "Mainapp"
PLACEHOLDER_APP_DISPLAY = "Main App"

SKIP_PARTS = {
    ".git",
    ".venv",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    "media",
    "staticfiles",
}

SKIP_FILES = {
    "do.py",
}


def normalize_identifier(raw: str) -> str:
    value = re.sub(r"[^0-9A-Za-z]+", "_", raw).strip("_").lower()
    value = re.sub(r"_+", "_", value)
    if not value:
        raise ValueError("name cannot be empty after normalization")
    if value[0].isdigit():
        raise ValueError("name cannot start with a digit")
    return value


def to_slug(identifier: str) -> str:
    return identifier.replace("_", "-")


def to_title(identifier: str) -> str:
    return "".join(part.capitalize() for part in identifier.split("_"))


def to_display(identifier: str) -> str:
    return " ".join(part.capitalize() for part in identifier.split("_"))


def iter_text_files(root: Path):
    current_script = Path(__file__).resolve()
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if any(part in SKIP_PARTS for part in path.parts):
            continue
        if any(part.endswith(".egg-info") for part in path.parts):
            continue
        if path == current_script:
            continue
        if path.name in SKIP_FILES:
            continue
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw:
            continue
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        yield path


def replace_in_files(root: Path, replacements: list[tuple[str, str]], dry_run: bool) -> list[Path]:
    changed_files: list[Path] = []
    for path in iter_text_files(root):
        original = path.read_text(encoding="utf-8")
        updated = original
        for old, new in replacements:
            updated = updated.replace(old, new)
        if updated != original:
            changed_files.append(path)
            if not dry_run:
                path.write_text(updated, encoding="utf-8")
    return changed_files


def rename_path(source: Path, target: Path, dry_run: bool) -> str:
    if source.exists():
        if target.exists():
            raise FileExistsError(f"Target already exists while source is still present: {target}")
        if dry_run:
            return "would_rename"
        source.rename(target)
        return "renamed"
    if target.exists():
        return "already_renamed"
    return "missing"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Rename the Django template project package, app package, and placeholders."
    )
    parser.add_argument("--project-name", required=True, help="Target project name.")
    parser.add_argument("--app-name", required=True, help="Target main app name.")
    parser.add_argument("--dry-run", action="store_true", help="Show what would change.")
    args = parser.parse_args()

    root = Path(__file__).resolve().parents[1]

    project_identifier = normalize_identifier(args.project_name)
    app_identifier = normalize_identifier(args.app_name)

    replacements = [
        (PLACEHOLDER_PROJECT_DISPLAY, to_display(project_identifier)),
        (PLACEHOLDER_PROJECT_TITLE, to_title(project_identifier)),
        (PLACEHOLDER_PROJECT_SLUG, to_slug(project_identifier)),
        (PLACEHOLDER_PROJECT, project_identifier),
        (PLACEHOLDER_APP_DISPLAY, to_display(app_identifier)),
        (PLACEHOLDER_APP_TITLE, to_title(app_identifier)),
        (PLACEHOLDER_APP, app_identifier),
    ]
    replacements.sort(key=lambda item: len(item[0]), reverse=True)

    changed_files = replace_in_files(root, replacements, args.dry_run)

    app_source = root / "src" / "apps" / PLACEHOLDER_APP
    app_target = root / "src" / "apps" / app_identifier
    project_source = root / "src" / PLACEHOLDER_PROJECT
    project_target = root / "src" / project_identifier

    renamed_paths: list[tuple[Path, Path]] = []
    already_renamed_paths: list[tuple[Path, Path]] = []
    for source, target in (
        (project_source, project_target),
        (app_source, app_target),
    ):
        status = rename_path(source, target, args.dry_run)
        if status in {"would_rename", "renamed"}:
            renamed_paths.append((source, target))
        elif status == "already_renamed":
            already_renamed_paths.append((source, target))

    app_templates_root = app_target if app_target.exists() else app_source
    templates_source = app_templates_root / "templates" / PLACEHOLDER_APP
    if not templates_source.exists():
        fallback_templates_source = app_source / "templates" / PLACEHOLDER_APP
        if fallback_templates_source.exists():
            templates_source = fallback_templates_source
    templates_target = app_templates_root / "templates" / app_identifier
    templates_status = rename_path(templates_source, templates_target, args.dry_run)
    if templates_status in {"would_rename", "renamed"}:
        renamed_paths.append((templates_source, templates_target))
    elif templates_status == "already_renamed":
        already_renamed_paths.append((templates_source, templates_target))

    print(f"Project package: {PLACEHOLDER_PROJECT} -> {project_identifier}")
    print(f"Project slug: {PLACEHOLDER_PROJECT_SLUG} -> {to_slug(project_identifier)}")
    print(f"Main app: {PLACEHOLDER_APP} -> {app_identifier}")
    print(f"Updated files: {len(changed_files)}")
    for path in changed_files:
        print(f"  file: {path.relative_to(root)}")
    for source, target in renamed_paths:
        print(f"  path: {source.relative_to(root)} -> {target.relative_to(root)}")
    for source, target in already_renamed_paths:
        print(f"  already: {source.relative_to(root)} -> {target.relative_to(root)}")

    if args.dry_run:
        print("Dry run only. No files were modified.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
