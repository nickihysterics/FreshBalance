from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer

from apps.orders.public_status import (
    build_public_order_status_response,
    get_public_order_status_order,
)
from apps.orders.realtime import (
    backoffice_live_group_name,
    normalize_public_order_number,
    public_order_status_group_name,
)
from apps.staff.access import (
    BACKOFFICE_ALERT_ROLES,
    INVENTORY_ROLES,
    KITCHEN_ROLES,
    ORDER_DESK_ROLES,
    OVERVIEW_ROLES,
    PROCUREMENT_ROLES,
    REPORTING_ROLES,
    SHIFT_CLOSE_ROLES,
    SHIFT_OPEN_ROLES,
    STOCKTAKE_ROLES,
    user_has_any_role,
)

BACKOFFICE_LIVE_ROLE_MAP = {
    "alerts": BACKOFFICE_ALERT_ROLES,
    "overview": OVERVIEW_ROLES,
    "inventory": INVENTORY_ROLES,
    "orders": ORDER_DESK_ROLES,
    "kitchen": KITCHEN_ROLES,
    "procurement": PROCUREMENT_ROLES,
    "reports": REPORTING_ROLES,
    "stocktake": STOCKTAKE_ROLES,
    "shifts": SHIFT_OPEN_ROLES | SHIFT_CLOSE_ROLES,
}


class PublicOrderStatusConsumer(AsyncJsonWebsocketConsumer):
    async def connect(self):
        raw_order_number = self.scope.get("url_route", {}).get("kwargs", {}).get("order_number", "")
        self.order_number = normalize_public_order_number(raw_order_number)
        initial_payload = await self._build_response_payload(self.order_number)
        if not self.order_number or not initial_payload["ok"]:
            await self.close(code=4404)
            return

        self.group_name = public_order_status_group_name(self.order_number)
        await self.channel_layer.group_add(self.group_name, self.channel_name)
        await self.accept()
        await self.send_json({"kind": "order-status", **initial_payload})

    async def disconnect(self, close_code):
        group_name = getattr(self, "group_name", "")
        if group_name:
            await self.channel_layer.group_discard(group_name, self.channel_name)

    async def receive_json(self, content, **kwargs):
        if content.get("action") == "ping":
            await self.send_json(
                {
                    "kind": "pong",
                    "order_number": self.order_number,
                }
            )

    async def order_status_refresh(self, event):
        payload = await self._build_response_payload(event["order_number"])
        await self.send_json({"kind": "order-status", **payload})

    @database_sync_to_async
    def _build_response_payload(self, order_number):
        order, lookup_number = get_public_order_status_order(order_number)
        return build_public_order_status_response(order, lookup_number)


class BackofficeLiveConsumer(AsyncJsonWebsocketConsumer):
    async def connect(self):
        self.channel_key = self.scope.get("url_route", {}).get("kwargs", {}).get("channel_key", "")
        self.group_name = backoffice_live_group_name(self.channel_key)
        if not self.group_name:
            await self.close(code=4404)
            return
        if not await self._can_access_channel(self.channel_key):
            await self.close(code=4403)
            return

        await self.channel_layer.group_add(self.group_name, self.channel_name)
        await self.accept()
        await self.send_json({"kind": "backoffice-ready", "channel": self.channel_key})

    async def disconnect(self, close_code):
        group_name = getattr(self, "group_name", "")
        if group_name:
            await self.channel_layer.group_discard(group_name, self.channel_name)

    async def receive_json(self, content, **kwargs):
        if content.get("action") == "ping":
            await self.send_json({"kind": "pong", "channel": self.channel_key})

    async def backoffice_live_refresh(self, event):
        await self.send_json({"kind": "backoffice-refresh", "channel": self.channel_key})

    @database_sync_to_async
    def _can_access_channel(self, channel_key):
        allowed_roles = BACKOFFICE_LIVE_ROLE_MAP.get(channel_key)
        if not allowed_roles:
            return False
        return user_has_any_role(self.scope.get("user"), allowed_roles)
