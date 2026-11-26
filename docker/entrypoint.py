#!/usr/bin/env python3
from __future__ import annotations

import os
import socket
import sys
import time


def wait_for_service(name: str, host: str, port: int) -> None:
    print(f"Waiting for {name} at {host}:{port}...", flush=True)
    while True:
        try:
            with socket.create_connection((host, port), timeout=1):
                return
        except OSError:
            time.sleep(1)


def main() -> None:
    command = sys.argv[1:]
    if not command:
        raise SystemExit("No container command was provided.")

    wait_for_service("postgres", os.getenv("POSTGRES_HOST", "postgres"), int(os.getenv("POSTGRES_PORT", "5432")))
    wait_for_service("redis", os.getenv("REDIS_HOST", "redis"), int(os.getenv("REDIS_PORT", "6379")))

    os.execvp(command[0], command)


if __name__ == "__main__":
    main()
