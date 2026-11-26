#!/usr/bin/env python3
import os
import sys
from pathlib import Path


def main() -> None:
    root_dir = Path(__file__).resolve().parent
    src_dir = root_dir / "src"

    if str(src_dir) not in sys.path:
        sys.path.insert(0, str(src_dir))

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "workspace.settings")

    try:
        from django.core.management import execute_from_command_line
    except ImportError as exc:
        raise ImportError(
            "Django is not installed in this Python environment. "
            "Use `python ./do.py` for the Docker workflow or run manage.py inside the web container."
        ) from exc

    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
