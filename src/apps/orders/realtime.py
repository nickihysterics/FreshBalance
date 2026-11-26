import re

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import transaction

from apps.orders.public_status import normalize_public_order_number

GROUP_SANITIZE_RE = re.compile(r"[^a-zA-Z0-9.-]")
BACKOFFICE_LIVE_CHANNELS = {
    "alerts": "backoffice-alerts",
    "overview": "backoffice-overview",
    "inventory": "backoffice-inventory",
    "orders": "backoffice-order-desk",
    "kitchen": "backoffice-kitchen",
    "procurement": "backoffice-procurement",
    "reports": "backoffice-reports",
    "stocktake": "backoffice-stocktake",
    "shifts": "backoffice-shifts",
}


def public_order_status_group_name(order_number):
    normalized = normalize_public_order_number(order_number)
    sanitized = GROUP_SANITIZE_RE.sub("-", normalized).strip("-").lower() or "unknown"
    return f"public-order-status-{sanitized}"


def backoffice_live_group_name(channel_key):
    return BACKOFFICE_LIVE_CHANNELS.get(channel_key, "")


def notify_public_order_status_refresh(order_number):
    normalized = normalize_public_order_number(order_number)
    if not normalized:
        return

    channel_layer = get_channel_layer()
    if channel_layer is None:
        return

    def _send():
        async_to_sync(channel_layer.group_send)(
            public_order_status_group_name(normalized),
            {
                "type": "order.status.refresh",
                "order_number": normalized,
            },
        )

    transaction.on_commit(_send)


def notify_backoffice_live_refresh(*channel_keys):
    group_names = [backoffice_live_group_name(channel_key) for channel_key in channel_keys]
    group_names = [group_name for group_name in group_names if group_name]
    if not group_names:
        return

    channel_layer = get_channel_layer()
    if channel_layer is None:
        return

    def _send():
        for group_name in group_names:
            async_to_sync(channel_layer.group_send)(
                group_name,
                {
                    "type": "backoffice.live.refresh",
                    "group_name": group_name,
                },
            )

    transaction.on_commit(_send)
