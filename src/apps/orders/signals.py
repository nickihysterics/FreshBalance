from django.db.models.signals import post_save
from django.dispatch import receiver

from apps.orders.models import CustomerOrder, OrderPayment
from apps.orders.realtime import notify_backoffice_live_refresh, notify_public_order_status_refresh


@receiver(post_save, sender=CustomerOrder, dispatch_uid="orders.customer_order_status_refresh")
def customer_order_status_refresh(sender, instance, **kwargs):
    if instance.source == CustomerOrder.Source.WEBSITE:
        notify_public_order_status_refresh(instance.order_number)
    notify_backoffice_live_refresh("orders", "kitchen")


@receiver(post_save, sender=OrderPayment, dispatch_uid="orders.order_payment_status_refresh")
def order_payment_status_refresh(sender, instance, **kwargs):
    if instance.order.source == CustomerOrder.Source.WEBSITE:
        notify_public_order_status_refresh(instance.order.order_number)
    notify_backoffice_live_refresh("orders", "kitchen")
