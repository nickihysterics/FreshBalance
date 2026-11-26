#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = ROOT_DIR / "scripts"

PLACEHOLDER_PROJECT_DIR = ROOT_DIR / "src" / "template_project"
PLACEHOLDER_APP_DIR = ROOT_DIR / "src" / "apps" / "mainapp"
PLACEHOLDER_PROJECT_SLUG = "template-project"


def run(command: list[str], *, cwd: Path | None = None) -> None:
    rendered = " ".join(command)
    print(f"$ {rendered}", flush=True)
    subprocess.run(command, cwd=cwd or ROOT_DIR, check=True)


def run_quiet(command: list[str]) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            command,
            cwd=ROOT_DIR,
            check=True,
            capture_output=True,
            text=True,
        )
    except (FileNotFoundError, subprocess.CalledProcessError):
        return None


def parse_env_file(env_path: Path) -> dict[str, str]:
    if not env_path.exists():
        return {}

    values: dict[str, str] = {}
    for line in env_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def normalize_compose_project_name(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9_-]", "", value.lower())
    return normalized or "project"


def get_runtime_env() -> dict[str, str]:
    env = parse_env_file(ROOT_DIR / ".env")
    if env:
        return env
    return parse_env_file(ROOT_DIR / ".env.example")


def get_compose_project_name() -> str:
    env = get_runtime_env()
    return env.get("PROJECT_SLUG", PLACEHOLDER_PROJECT_SLUG)


def get_compose_command(*args: str) -> list[str]:
    return ["docker", "compose", "-p", get_compose_project_name(), *args]


def get_related_compose_candidates() -> list[str]:
    current_project = get_compose_project_name()
    legacy_directory_project = normalize_compose_project_name(ROOT_DIR.name)
    candidates: list[str] = []
    for candidate in (
        legacy_directory_project,
        PLACEHOLDER_PROJECT_SLUG,
        current_project,
    ):
        if candidate and candidate not in candidates:
            candidates.append(candidate)
    return candidates


def list_related_docker_projects() -> list[dict[str, object]]:
    ps_result = run_quiet(
        [
            "docker",
            "ps",
            "-a",
            "--format",
            '{{.Names}}|{{.Label "com.docker.compose.project"}}',
        ]
    )
    volumes_result = run_quiet(["docker", "volume", "ls", "--format", "{{.Name}}"])
    if ps_result is None or volumes_result is None:
        return []

    container_rows: list[tuple[str, str]] = []
    for line in ps_result.stdout.splitlines():
        if "|" not in line:
            continue
        name, project = line.split("|", 1)
        if project:
            container_rows.append((name.strip(), project.strip()))

    volume_names = [line.strip() for line in volumes_result.stdout.splitlines() if line.strip()]

    resources: list[dict[str, object]] = []
    current_project = get_compose_project_name()
    legacy_directory_project = normalize_compose_project_name(ROOT_DIR.name)

    for project in get_related_compose_candidates():
        containers = [name for name, compose_project in container_rows if compose_project == project]
        volumes = [name for name in volume_names if name.startswith(f"{project}_")]
        if not containers and not volumes:
            continue

        note = ""
        if project == current_project:
            note = "current project"
        elif project == legacy_directory_project:
            note = "legacy project from folder name"
        elif project == PLACEHOLDER_PROJECT_SLUG:
            note = "legacy template project"

        resources.append(
            {
                "project": project,
                "containers": containers,
                "volumes": volumes,
                "note": note,
            }
        )

    return resources


def placeholders_exist() -> bool:
    return PLACEHOLDER_PROJECT_DIR.exists() or PLACEHOLDER_APP_DIR.exists()


def can_prompt() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def template_has_been_renamed() -> bool:
    return get_compose_project_name() != PLACEHOLDER_PROJECT_SLUG or not placeholders_exist()


def list_conflicting_postgres_projects() -> list[dict[str, object]]:
    if not template_has_been_renamed():
        return []

    current_project = get_compose_project_name()
    conflicts: list[dict[str, object]] = []

    for item in list_related_docker_projects():
        project = str(item["project"])
        if project == current_project:
            continue

        volumes = [str(name) for name in item["volumes"]]
        postgres_volume = f"{project}_postgres_data"
        if postgres_volume not in volumes:
            continue

        conflicts.append(
            {
                **item,
                "postgres_volume": postgres_volume,
            }
        )

    return conflicts


def prompt_docker_cleanup() -> None:
    if not can_prompt():
        return

    resources = list_conflicting_postgres_projects()
    if not resources:
        return

    print("Found old Postgres data that can conflict with the renamed project:", flush=True)
    for index, item in enumerate(resources, start=1):
        project = str(item["project"])
        containers = [str(name) for name in item["containers"]]
        note = str(item["note"])
        parts = []
        if any("postgres" in name for name in containers):
            parts.append("postgres container")
        parts.append(f"volume: {item['postgres_volume']}")
        details = ", ".join(parts) if parts else "no resources"
        suffix = f" [{note}]" if note else ""
        print(f"{index}. {project} ({details}){suffix}", flush=True)

    answer = input(
        "Enter project numbers to remove before continue (example: 1 or 1,2), or press Enter to keep them: "
    ).strip()
    if not answer:
        return

    selected_indexes: list[int] = []
    for chunk in answer.replace(" ", "").split(","):
        if not chunk:
            continue
        if not chunk.isdigit():
            print(f"Ignoring invalid selection: {chunk}", flush=True)
            continue
        index = int(chunk)
        if 1 <= index <= len(resources) and index not in selected_indexes:
            selected_indexes.append(index)
        else:
            print(f"Ignoring invalid selection: {chunk}", flush=True)

    for index in selected_indexes:
        project = str(resources[index - 1]["project"])
        run(["docker", "compose", "-p", project, "down", "-v", "--remove-orphans"])


def prompt_rename_values() -> tuple[str | None, str | None]:
    print(
        "Template placeholders are still present. Enter names to rename the template now, "
        "or leave project name empty to continue without rename.",
        flush=True,
    )
    project_name = input("Project name: ").strip()
    if not project_name:
        print("Continuing without rename.", flush=True)
        return None, None

    while True:
        app_name = input("Main app name: ").strip()
        if app_name:
            return project_name, app_name
        print("Main app name is required.", flush=True)


def maybe_rename(project_name: str | None, app_name: str | None, skip_rename: bool) -> bool:
    if skip_rename:
        print("Rename step skipped.", flush=True)
        return False

    if bool(project_name) != bool(app_name):
        raise SystemExit("Pass both --project-name and --app-name together.")

    if not project_name and not app_name:
        if placeholders_exist():
            if can_prompt():
                project_name, app_name = prompt_rename_values()
                if not project_name and not app_name:
                    return False
            else:
                print(
                    "Template placeholders are still present. Rename was not requested. "
                    "Rerun with --project-name <name> --app-name <name> to rename the template, "
                    "or run from an interactive console to be prompted automatically.",
                    flush=True,
                )
                return False
        else:
            return False

    run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "rename_template.py"),
            "--project-name",
            project_name,
            "--app-name",
            app_name,
        ]
    )
    return True


def delete_path_robustly(path: Path) -> bool:
    def retry_with_write_access(func, target: str, _excinfo: BaseException) -> None:
        os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
        func(target)

    attempts = 2 if os.name == "nt" else 1
    for attempt in range(attempts):
        try:
            if path.is_dir():
                shutil.rmtree(path, onexc=retry_with_write_access)
            else:
                path.chmod(stat.S_IWRITE | stat.S_IREAD)
                path.unlink()
            return True
        except OSError:
            if attempt + 1 == attempts:
                return False
            time.sleep(0.3)

    return False


def remove_git_metadata() -> None:
    git_path = ROOT_DIR / ".git"
    if not git_path.exists():
        return

    if delete_path_robustly(git_path):
        print("Removed inherited .git metadata.", flush=True)
        return

    print(
        "Warning: could not remove inherited .git metadata automatically. "
        "Remove the .git folder manually if you want a clean project copy.",
        flush=True,
    )


def ensure_env() -> None:
    run([sys.executable, str(SCRIPTS_DIR / "ensure_env.py")])


def prepare_project() -> None:
    ensure_env()
    prompt_docker_cleanup()


def print_next_steps() -> None:
    project_name = get_compose_project_name()
    print("Project setup is complete.", flush=True)
    print("Next commands:", flush=True)
    print(f"  docker compose -p {project_name} up --build", flush=True)
    print(f"  docker compose -p {project_name} up -d --build", flush=True)
    print(f"  docker compose -p {project_name} down", flush=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="One-time setup entry point for renaming the template and preparing .env."
    )
    parser.add_argument("--project-name", help="New project name for template rename.")
    parser.add_argument("--app-name", help="New main app name for template rename.")
    parser.add_argument(
        "--prepare-only",
        action="store_true",
        help="Deprecated. do.py now always performs setup only and does not start containers.",
    )
    parser.add_argument(
        "--skip-rename",
        action="store_true",
        help="Skip template rename even if project/app names are provided.",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()

    renamed_template = maybe_rename(args.project_name, args.app_name, args.skip_rename)
    prepare_project()

    if renamed_template:
        remove_git_metadata()

    print_next_steps()
    return 0


if __name__ == "__main__":
    sys.exit(main())
