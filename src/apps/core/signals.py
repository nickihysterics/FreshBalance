from django.db.models.signals import post_save
from django.dispatch import receiver

from apps.core.models import ActionLog
from apps.orders.realtime import notify_backoffice_live_refresh


@receiver(post_save, sender=ActionLog, dispatch_uid="core.action_log_backoffice_live_refresh")
def action_log_backoffice_live_refresh(sender, instance, **kwargs):
    notify_backoffice_live_refresh(
        "alerts",
        "overview",
        "inventory",
        "procurement",
        "reports",
        "stocktake",
        "shifts",
    )
