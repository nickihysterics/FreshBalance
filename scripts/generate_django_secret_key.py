#!/usr/bin/env python3
import secrets
import string
import sys

SAFE_CHARS = string.ascii_letters + string.digits + "!@%^&*(-_=+)"


def generate_secret_key(length: int = 50) -> str:
    if length < 1:
        raise ValueError("length must be >= 1")
    return "".join(secrets.choice(SAFE_CHARS) for _ in range(length))


def main() -> None:
    length = 50
    if len(sys.argv) > 1:
        try:
            length = int(sys.argv[1])
        except ValueError as exc:
            raise SystemExit("Length must be an integer.") from exc
    print(generate_secret_key(length))


if __name__ == "__main__":
    main()
