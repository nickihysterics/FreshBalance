from __future__ import annotations

from django.conf import settings
from django.core.management import BaseCommand, CommandError, call_command

from apps.core.healthchecks import build_readiness_report


class Command(BaseCommand):
    help = "Run deployment and readiness checks before a release."

    def add_arguments(self, parser):
        parser.add_argument(
            "--skip-deploy-check",
            action="store_true",
            help="Skip 'check --deploy'.",
        )
        parser.add_argument(
            "--skip-cache",
            action="store_true",
            help="Skip cache readiness probe.",
        )

    def handle(self, *args, **options):
        issues = []

        if settings.SECRET_KEY == "unsafe-secret-key":
            issues.append("DJANGO_SECRET_KEY still uses the unsafe default value.")
        if not settings.ALLOWED_HOSTS:
            issues.append("DJANGO_ALLOWED_HOSTS is empty.")
        if settings.ENVIRONMENT == "production" and settings.DEBUG:
            issues.append("DJANGO_DEBUG must be disabled in production.")

        if not options["skip_deploy_check"]:
            self.stdout.write("Running Django deploy checks...")
            call_command("check", deploy=True, fail_level="WARNING")

        readiness = build_readiness_report(include_cache=not options["skip_cache"])
        if not readiness["ok"]:
            for check_name, check in readiness["checks"].items():
                if not check["ok"]:
                    issues.append(
                        f"{check_name} readiness check failed: {check.get('error', 'unknown error')}"
                    )

        if issues:
            raise CommandError("\n".join(issues))

        self.stdout.write(
            self.style.SUCCESS(
                "Pre-release checks passed: deploy configuration and runtime dependencies look healthy."
            )
        )
