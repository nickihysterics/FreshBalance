#!/usr/bin/env python3
import os
import sys
from pathlib import Path


def main() -> None:
    src_dir = Path(__file__).resolve().parent
    root_dir = src_dir.parent

    if str(src_dir) not in sys.path:
        sys.path.insert(0, str(src_dir))

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "workspace.settings")

    try:
        from django.core.management import execute_from_command_line
    except ImportError as exc:
        raise ImportError(
            "Django is not installed in this Python environment. "
            "Run manage.py inside the web container or build the Docker stack first."
        ) from exc

    os.chdir(root_dir)
    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
