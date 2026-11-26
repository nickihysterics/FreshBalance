from __future__ import annotations

from uuid import uuid4

from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.utils import timezone


def _serialize_exception(exc: Exception) -> str:
    return f"{exc.__class__.__name__}: {exc}"


def check_database_health() -> dict[str, object]:
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            row = cursor.fetchone()
    except Exception as exc:  # pragma: no cover - exercised via tests with mocking
        return {
            "ok": False,
            "backend": settings.DATABASES["default"]["ENGINE"],
            "error": _serialize_exception(exc),
        }

    return {
        "ok": bool(row and row[0] == 1),
        "backend": settings.DATABASES["default"]["ENGINE"],
    }


def check_cache_health() -> dict[str, object]:
    cache_backend = settings.CACHES["default"]["BACKEND"]
    probe_key = f"healthcheck:{uuid4().hex}"
    try:
        cache.set(probe_key, "ok", timeout=5)
        cached_value = cache.get(probe_key)
        cache.delete(probe_key)
    except Exception as exc:  # pragma: no cover - exercised via tests with mocking
        return {
            "ok": False,
            "backend": cache_backend,
            "error": _serialize_exception(exc),
        }

    return {
        "ok": cached_value == "ok",
        "backend": cache_backend,
    }


def build_liveness_report() -> dict[str, object]:
    return {
        "status": "ok",
        "project": settings.PROJECT_SLUG,
        "environment": settings.ENVIRONMENT,
        "timestamp": timezone.localtime().isoformat(),
    }


def build_readiness_report(*, include_cache: bool = True) -> dict[str, object]:
    checks = {
        "database": check_database_health(),
    }
    if include_cache:
        checks["cache"] = check_cache_health()

    return {
        "ok": all(check["ok"] for check in checks.values()),
        "status": "ok" if all(check["ok"] for check in checks.values()) else "degraded",
        "project": settings.PROJECT_SLUG,
        "environment": settings.ENVIRONMENT,
        "timestamp": timezone.localtime().isoformat(),
        "checks": checks,
    }
