from pathlib import Path

from django.conf import settings
from django.core.management import CommandError
from django.core.management.commands.startapp import Command as DjangoStartAppCommand


class Command(DjangoStartAppCommand):
    help = (
        "Creates a Django app directory structure in src/apps/<app_name> by default, "
        "or in the given directory."
    )

    def handle(self, **options):
        app_name = options["name"]
        target_dir = options.get("directory")

        if not target_dir:
            target_path = Path(settings.APPS_DIR) / "apps" / app_name
            if target_path.exists():
                raise CommandError(f"'{target_path}' already exists")
            target_path.parent.mkdir(parents=True, exist_ok=True)
            target_path.mkdir()
            options["directory"] = str(target_path)

        super().handle(**options)
