#!/usr/bin/env python3
import sys
from pathlib import Path

from generate_django_secret_key import generate_secret_key

PLACEHOLDERS = {"", "__GENERATE_ME__", "changeme", "change-me"}
LEGACY_LOCAL_HOSTS = {"127.0.0.1", "localhost"}


def parse_env(text: str) -> dict[str, str]:
    env: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        env[key.strip()] = value.strip()
    return env


def update_lines(lines: list[str], updates: dict[str, str]) -> list[str]:
    rendered = []
    seen: set[str] = set()
    for line in lines:
        if "=" not in line or line.lstrip().startswith("#"):
            rendered.append(line)
            continue
        key, _value = line.split("=", 1)
        key = key.strip()
        if key in updates:
            rendered.append(f"{key}={updates[key]}")
            seen.add(key)
        else:
            rendered.append(line)

    for key, value in updates.items():
        if key not in seen:
            rendered.append(f"{key}={value}")
    return rendered


def migrate_legacy_local_values(parsed: dict[str, str]) -> dict[str, str]:
    updates: dict[str, str] = {}

    if parsed.get("POSTGRES_HOST") in LEGACY_LOCAL_HOSTS:
        updates["POSTGRES_HOST"] = "postgres"

    if parsed.get("REDIS_HOST") in LEGACY_LOCAL_HOSTS:
        updates["REDIS_HOST"] = "redis"

    database_url = parsed.get("DATABASE_URL", "")
    if "@127.0.0.1:" in database_url or "@localhost:" in database_url:
        updates["DATABASE_URL"] = (
            database_url.replace("@127.0.0.1:", "@postgres:")
            .replace("@localhost:", "@postgres:")
        )

    for key in ("REDIS_URL", "CELERY_BROKER_URL", "CELERY_RESULT_BACKEND"):
        value = parsed.get(key, "")
        if value.startswith("redis://127.0.0.1:"):
            updates[key] = value.replace("redis://127.0.0.1:", "redis://redis:", 1)
        elif value.startswith("redis://localhost:"):
            updates[key] = value.replace("redis://localhost:", "redis://redis:", 1)

    return updates


def main() -> int:
    root_dir = Path(__file__).resolve().parents[1]
    env_example = root_dir / ".env.example"
    env_file = root_dir / ".env"

    if not env_example.exists():
        raise SystemExit(".env.example is missing.")

    if not env_file.exists():
        env_file.write_text(env_example.read_text(encoding="utf-8"), encoding="utf-8")
        print(f"Created {env_file.name} from {env_example.name}.")

    content = env_file.read_text(encoding="utf-8")
    parsed = parse_env(content)
    updates: dict[str, str] = {}

    if parsed.get("DJANGO_SECRET_KEY", "") in PLACEHOLDERS:
        updates["DJANGO_SECRET_KEY"] = generate_secret_key(64)

    project_slug = parsed.get("PROJECT_SLUG", "").strip()
    if project_slug and parsed.get("COMPOSE_PROJECT_NAME", "").strip() != project_slug:
        updates["COMPOSE_PROJECT_NAME"] = project_slug

    if not parsed.get("NGINX_PORT", "").strip():
        updates["NGINX_PORT"] = parsed.get("WEB_PORT", "80").strip() or "80"

    updates.update(migrate_legacy_local_values(parsed))

    if not updates:
        print(f"{env_file.name} is ready.")
        return 0

    new_lines = update_lines(content.splitlines(), updates)
    env_file.write_text("\n".join(new_lines) + "\n", encoding="utf-8")

    for key in updates:
        print(f"Updated {key} in {env_file.name}.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
