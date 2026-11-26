from django.db.models import Prefetch
from django.utils import timezone

from apps.orders.models import CustomerOrder, OrderPayment


def normalize_public_order_number(raw_value):
    return str(raw_value or "").strip().upper()


def get_public_order_status_order(raw_order_number):
    lookup_number = normalize_public_order_number(raw_order_number)
    if not lookup_number:
        return None, ""
    order = (
        CustomerOrder.objects.only(
            "id",
            "order_number",
            "status",
            "payment_status",
            "payment_method",
            "comment",
            "created_at",
            "paid_at",
            "refunded_at",
            "updated_at",
        )
        .prefetch_related(
            Prefetch(
                "payments",
                queryset=OrderPayment.objects.only(
                    "id",
                    "order_id",
                    "number",
                    "payment_method",
                    "operation_type",
                    "status",
                    "provider_code",
                    "processed_at",
                ).order_by("-processed_at", "-id"),
            )
        )
        .filter(
            source=CustomerOrder.Source.WEBSITE,
            order_number=lookup_number,
        )
        .first()
    )
    if order is not None:
        _attach_public_payment_state(order)
    return order, lookup_number


def _format_public_order_datetime(value, *, pattern="%d.%m.%Y %H:%M"):
    if not value:
        return ""
    return timezone.localtime(value).strftime(pattern)


def _payment_provider_label(provider_code):
    return {
        "cash_desk": "Касса",
        "card_terminal": "Терминал",
        "sbp_qr": "СБП QR",
        "online_gateway": "Онлайн-шлюз",
        "manual": "Ручная фиксация",
    }.get(provider_code, provider_code or "")


def _attach_public_payment_state(order):
    payments = list(order.payments.all())
    for payment in payments:
        payment.provider_label = _payment_provider_label(payment.provider_code)
    successful_operations = [payment for payment in payments if payment.is_successful]
    successful_charges = [payment for payment in successful_operations if payment.is_charge]
    successful_refunds = [payment for payment in successful_operations if payment.is_refund]
    order.public_payment_operations = payments
    order.public_latest_charge = successful_charges[0] if successful_charges else None
    order.public_latest_refund = successful_refunds[0] if successful_refunds else None
    return order


def _serialize_public_payment(payment):
    if payment is None:
        return None
    return {
        "number": payment.number,
        "payment_method_label": payment.get_payment_method_display(),
        "provider_label": getattr(payment, "provider_label", _payment_provider_label(payment.provider_code)),
        "status_label": payment.get_status_display(),
        "processed_at": _format_public_order_datetime(payment.processed_at),
    }


def build_public_order_payment_meta(order):
    latest_charge = getattr(order, "public_latest_charge", None)
    latest_refund = getattr(order, "public_latest_refund", None)
    return {
        "created_at": _format_public_order_datetime(order.created_at),
        "comment": order.comment or "",
        "paid_at": _format_public_order_datetime(order.paid_at),
        "payment_method_label": order.get_payment_method_display() if order.payment_method else "",
        "receipt_available": latest_charge is not None,
        "latest_charge": _serialize_public_payment(latest_charge),
        "latest_refund": _serialize_public_payment(latest_refund),
    }


def build_public_order_journey(order):
    status = order.status
    payment_status = order.payment_status
    steps = [
        {
            "label": "Оплачен",
            "done": payment_status in {
                CustomerOrder.PaymentStatus.PAID,
                CustomerOrder.PaymentStatus.REFUNDED,
            },
        },
        {
            "label": "Готовится",
            "done": status in {
                CustomerOrder.Status.PREPARING,
                CustomerOrder.Status.READY,
                CustomerOrder.Status.COMPLETED,
            },
        },
        {
            "label": "Готов",
            "done": status in {
                CustomerOrder.Status.READY,
                CustomerOrder.Status.COMPLETED,
            },
        },
        {
            "label": "Выдан",
            "done": status == CustomerOrder.Status.COMPLETED,
        },
    ]
    if payment_status == CustomerOrder.PaymentStatus.REFUNDED:
        headline = "Возврат оформлен"
        note = "Оплата отменена. Заказ закрыт и больше не находится в очереди."
    elif status == CustomerOrder.Status.CANCELLED:
        headline = "Заказ отменен"
        note = "Заказ снят с обработки. Если оплата уже проходила, возврат отражается отдельной операцией."
    elif status == CustomerOrder.Status.COMPLETED:
        headline = "Заказ выдан"
        note = "Заказ завершен. Номер можно сохранить для истории посещения."
    elif status == CustomerOrder.Status.READY:
        headline = "Можно забирать"
        note = "Заказ уже готов к выдаче на стойке."
    elif status == CustomerOrder.Status.PREPARING:
        headline = "Заказ готовится"
        note = "Кухня уже взяла заказ в работу."
    else:
        headline = "Заказ принят"
        note = "Оплата зафиксирована, заказ стоит в очереди на приготовление."
    return {
        "steps": steps,
        "headline": headline,
        "note": note,
    }


def build_public_order_customer_action(order):
    if order.payment_status == CustomerOrder.PaymentStatus.REFUNDED:
        return {
            "theme": "accent",
            "eyebrow": "Возврат оформлен",
            "title": "Заказ закрыт, оплата возвращена",
            "description": "Этот заказ больше не находится в работе. Если нужен новый, оформите его заново из меню.",
            "hint": "Проверьте клиентский чек и номер возврата в истории заказа.",
        }
    if order.status == CustomerOrder.Status.CANCELLED:
        return {
            "theme": "accent",
            "eyebrow": "Заказ отменен",
            "title": "Очередь по заказу закрыта",
            "description": "Стойка сняла заказ с обработки. При необходимости можно оформить новый заказ по актуальному меню.",
            "hint": "Если оплата уже проходила, возврат будет отражен отдельной операцией.",
        }
    if order.status == CustomerOrder.Status.COMPLETED:
        return {
            "theme": "stone",
            "eyebrow": "Заказ выдан",
            "title": "Заказ уже получен",
            "description": "Очередь завершена. Номер и чек можно сохранить для истории посещения.",
            "hint": "Если нужен чек, он доступен по короткой ссылке справа.",
        }
    if order.status == CustomerOrder.Status.READY:
        return {
            "theme": "accent",
            "eyebrow": "Готов к выдаче",
            "title": "Подойдите к стойке и назовите номер заказа",
            "description": "Заказ уже собран. Для выдачи достаточно показать номер или QR со страницы статуса.",
            "hint": f"Номер для выдачи: {order.order_number}.",
        }
    if order.status == CustomerOrder.Status.PREPARING:
        return {
            "theme": "brand",
            "eyebrow": "Кухня в работе",
            "title": "Ожидайте вызова на выдачу",
            "description": "Бариста уже готовит заказ. Оставьте страницу открытой, статус обновится автоматически.",
            "hint": "Когда заказ станет готов, блок сменится на инструкцию по выдаче.",
        }
    return {
        "theme": "brand",
        "eyebrow": "Очередь подтверждена",
        "title": "Заказ в очереди",
        "description": "Оплата уже зафиксирована. Заказ ждет начала приготовления, обновлять страницу вручную не нужно.",
        "hint": "Статус страницы обновляется автоматически каждые 15 секунд.",
    }


def build_public_order_attention(order):
    if order.payment_status == CustomerOrder.PaymentStatus.REFUNDED:
        return {
            "kind": "refunded",
            "theme": "accent",
            "title": "Оформлен возврат",
            "message": "Оплата возвращена. Заказ закрыт и больше не находится в очереди.",
            "highlight": True,
        }
    if order.status == CustomerOrder.Status.CANCELLED:
        return {
            "kind": "cancelled",
            "theme": "accent",
            "title": "Заказ отменен",
            "message": "Стойка сняла заказ с обработки. Очередь по этому номеру закрыта.",
            "highlight": True,
        }
    if order.status == CustomerOrder.Status.READY:
        return {
            "kind": "ready",
            "theme": "accent",
            "title": "Заказ готов",
            "message": "Можно подходить к стойке и забирать заказ по номеру.",
            "highlight": True,
        }
    if order.status == CustomerOrder.Status.COMPLETED:
        return {
            "kind": "completed",
            "theme": "stone",
            "title": "Заказ выдан",
            "message": "Очередь завершена. Номер и чек можно сохранить для истории.",
            "highlight": False,
        }
    return None


def build_public_order_status_payload(order):
    journey = build_public_order_journey(order)
    action = build_public_order_customer_action(order)
    attention = build_public_order_attention(order)
    return {
        "order_number": order.order_number,
        "status": order.status,
        "status_label": order.get_status_display(),
        "payment_status": order.payment_status,
        "payment_status_label": order.get_payment_status_display(),
        "headline": journey["headline"],
        "note": journey["note"],
        "steps": journey["steps"],
        "action": action,
        "attention": attention,
        "payment_meta": build_public_order_payment_meta(order),
        "updated_at": _format_public_order_datetime(order.updated_at),
        "final_state": order.status in {CustomerOrder.Status.COMPLETED, CustomerOrder.Status.CANCELLED}
        or order.payment_status == CustomerOrder.PaymentStatus.REFUNDED,
    }


def build_public_order_status_response(order, lookup_number):
    if order is None:
        return {
            "ok": False,
            "error": "not_found",
            "lookup_number": lookup_number,
        }
    return {
        "ok": True,
        "order": build_public_order_status_payload(order),
    }
