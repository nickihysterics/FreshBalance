#!/usr/bin/env python3
from __future__ import annotations

import os


def main() -> None:
    if os.getenv("DJANGO_ENV", "local") == "local":
        os.execvp(
            "python",
            ["python", "manage.py", "tailwind", "runserver", "0.0.0.0:8000"],
        )

    project_package = os.getenv("DJANGO_PROJECT_PACKAGE", "workspace")
    bind_host = os.getenv("DAPHNE_HOST", "0.0.0.0")
    bind_port = os.getenv("DAPHNE_PORT", "8000")
    os.execvp(
        "daphne",
        [
            "daphne",
            "-b",
            bind_host,
            "-p",
            bind_port,
            f"{project_package}.asgi:application",
        ],
    )


if __name__ == "__main__":
    main()
