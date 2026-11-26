import os
import re
import subprocess
import sys
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import BaseCommand, CommandError, call_command
from django.db import connection


class Command(BaseCommand):
    help = "Run migrations and create or update the initial superuser."

    def add_arguments(self, parser):
        parser.add_argument(
            "--skip-collectstatic",
            action="store_true",
            help="Skip collectstatic.",
        )
        parser.add_argument(
            "--skip-superuser",
            action="store_true",
            help="Skip superuser bootstrap.",
        )

    def handle(self, *args, **options):
        call_command("migrate", interactive=False)
        self.build_tailwind()

        if options["skip_collectstatic"] or settings.DEBUG:
            self.stdout.write("Skipping collectstatic in debug/local mode.")
        else:
            call_command("collectstatic", interactive=False, verbosity=0)

        self.ensure_auth_tables_ready()

        if not options["skip_superuser"]:
            self.ensure_superuser()

        self.stdout.write(self.style.SUCCESS("Project bootstrap completed."))

    def build_tailwind(self):
        manage_py = Path(settings.APPS_DIR) / "manage.py"
        subprocess.run(
            [sys.executable, str(manage_py), "tailwind", "build"],
            check=True,
            cwd=settings.APPS_DIR,
        )
        self.sanitize_tailwind_output()

    def sanitize_tailwind_output(self):
        dist_css = Path(settings.BASE_DIR) / "assets" / settings.TAILWIND_CLI_DIST_CSS
        if not dist_css.exists():
            return

        css = dist_css.read_text(encoding="utf-8")
        sanitized = re.sub(r"^/\*![\s\S]*?\*/\s*", "", css, count=1)
        if sanitized == css:
            return

        dist_css.write_text(sanitized, encoding="utf-8")

    def ensure_superuser(self):
        username = os.getenv("DJANGO_SUPERUSER_USERNAME")
        email = os.getenv("DJANGO_SUPERUSER_EMAIL")
        password = os.getenv("DJANGO_SUPERUSER_PASSWORD")

        if not username or not email or not password:
            self.stdout.write(
                self.style.WARNING(
                    "Superuser env vars are not fully configured. Skipping superuser bootstrap."
                )
            )
            return

        user_model = get_user_model()
        user, created = user_model.objects.get_or_create(
            username=username,
            defaults={
                "email": email,
                "is_staff": True,
                "is_superuser": True,
            },
        )

        if not created:
            user.email = email
            user.is_staff = True
            user.is_superuser = True

        user.set_password(password)
        user.save(update_fields=["email", "is_staff", "is_superuser", "password"])

        message = "Created initial superuser." if created else "Updated initial superuser."
        self.stdout.write(self.style.SUCCESS(message))

    def ensure_auth_tables_ready(self):
        user_table = get_user_model()._meta.db_table
        existing_tables = set(connection.introspection.table_names())
        if user_table in existing_tables:
            return

        raise CommandError(
            f"Expected table '{user_table}' is missing after 'migrate'. "
            "This usually means the Postgres volume contains stale or corrupted migration state. "
            "Run 'docker compose down -v --remove-orphans' and start the stack again."
        )
