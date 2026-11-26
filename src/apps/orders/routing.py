from django.urls import path

from apps.orders.consumers import BackofficeLiveConsumer, PublicOrderStatusConsumer

websocket_urlpatterns = [
    path("ws/orders/status/<str:order_number>/", PublicOrderStatusConsumer.as_asgi()),
    path("ws/backoffice/<str:channel_key>/", BackofficeLiveConsumer.as_asgi()),
]
