from .base import *  # noqa: F401,F403
from .base import STORAGES as BASE_STORAGES

DEBUG = True
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
TAILWIND_CLI_WATCH_MODE = "always"
STORAGES = {
    **BASE_STORAGES,
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
    },
}
WHITENOISE_AUTOREFRESH = True
WHITENOISE_USE_FINDERS = True
