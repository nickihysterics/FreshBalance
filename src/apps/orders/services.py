from collections import defaultdict
from decimal import Decimal
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.core.audit import log_action
from apps.core.models import ActionLog
from apps.inventory.services import (
    record_order_consumption,
    restore_order_consumption,
    restore_order_item_consumption,
)
from apps.orders.models import CustomerOrder, CustomerOrderItem, OrderPayment

ZERO = Decimal("0.00")

ORDER_STATUS_TRANSITIONS = {
    CustomerOrder.Status.NEW: {CustomerOrder.Status.PAID, CustomerOrder.Status.PREPARING},
    CustomerOrder.Status.PAID: {CustomerOrder.Status.PREPARING},
    CustomerOrder.Status.PREPARING: {CustomerOrder.Status.READY},
    CustomerOrder.Status.READY: {CustomerOrder.Status.COMPLETED},
}


def parse_order_selection(payload, menu_items, item_prefix="item_"):
    selected_items = []
    errors = []

    for item in menu_items:
        raw_quantity = payload.get(f"{item_prefix}{item.pk}", "").strip()
        if not raw_quantity:
            continue

        try:
            quantity = int(raw_quantity)
        except ValueError:
            errors.append(f"Количество для позиции '{item.name}' должно быть целым числом.")
            continue

        if quantity < 0:
            errors.append(f"Количество для позиции '{item.name}' не может быть отрицательным.")
            continue

        if quantity == 0:
            continue

        if item.manual_stop_list or not item.is_published:
            errors.append(f"Позиция '{item.name}' сейчас находится в стоп-листе.")
            continue

        if not item.recipe_items.exists():
            errors.append(f"Для позиции '{item.name}' не заполнена технологическая карта.")
            continue

        selected_items.append((item, quantity))

    if not selected_items and not errors:
        errors.append("Выберите хотя бы одну позицию для заказа.")

    errors.extend(_validate_aggregate_stock(selected_items))
    return selected_items, errors


def parse_public_order_selection(payload, menu_items):
    return parse_order_selection(payload, menu_items)


def _validate_aggregate_stock(selected_items):
    required_quantities = defaultdict(lambda: ZERO)
    ingredient_objects = {}
    errors = []

    for item, quantity in selected_items:
        for recipe_item in item.recipe_items.select_related("ingredient").all():
            required_quantities[recipe_item.ingredient_id] += recipe_item.quantity * Decimal(str(quantity))
            ingredient_objects[recipe_item.ingredient_id] = recipe_item.ingredient

    for ingredient_id, required_quantity in required_quantities.items():
        ingredient = ingredient_objects[ingredient_id]
        if ingredient.available_quantity < required_quantity:
            errors.append(
                (
                    f"Недостаточно остатка по ингредиенту '{ingredient.name}': "
                    f"нужно {required_quantity} {ingredient.get_unit_display()}, "
                    f"доступно {ingredient.available_quantity} {ingredient.get_unit_display()}."
                )
            )

    return errors


def _user_or_none(actor):
    return actor if actor is not None and getattr(actor, "is_authenticated", False) else None


def _payment_provider_code(payment_method):
    return {
        CustomerOrder.PaymentMethod.CASH: "cash_desk",
        CustomerOrder.PaymentMethod.CARD: "card_terminal",
        CustomerOrder.PaymentMethod.SBP: "sbp_qr",
        CustomerOrder.PaymentMethod.ONLINE: "online_gateway",
    }.get(payment_method, "manual")


def _payment_reference(order, payment_method):
    prefix = {
        CustomerOrder.PaymentMethod.CASH: "cash",
        CustomerOrder.PaymentMethod.CARD: "card",
        CustomerOrder.PaymentMethod.SBP: "sbp",
        CustomerOrder.PaymentMethod.ONLINE: "online",
    }.get(payment_method, "pay")
    return f"{prefix}-{timezone.localtime().strftime('%H%M%S')}-{uuid4().hex[:6].upper()}"


def _refund_reference(order, payment_method):
    prefix = {
        CustomerOrder.PaymentMethod.CASH: "cash-refund",
        CustomerOrder.PaymentMethod.CARD: "card-refund",
        CustomerOrder.PaymentMethod.SBP: "sbp-refund",
        CustomerOrder.PaymentMethod.ONLINE: "online-refund",
    }.get(payment_method, "refund")
    return f"{prefix}-{timezone.localtime().strftime('%H%M%S')}-{uuid4().hex[:6].upper()}"


def _successful_charge_payments(order):
    return list(
        order.payments.filter(
            operation_type=OrderPayment.OperationType.CHARGE,
            status=OrderPayment.Status.CAPTURED,
        ).order_by("-processed_at", "-id")
    )


def _successful_refund_payments(order):
    return list(
        order.payments.filter(
            operation_type=OrderPayment.OperationType.REFUND,
            status=OrderPayment.Status.CAPTURED,
        ).order_by("-processed_at", "-id")
    )


def _captured_payment_totals(order):
    captured_payments = order.payments.filter(status=OrderPayment.Status.CAPTURED)
    charge_total = sum(
        (
            payment.amount
            for payment in captured_payments
            if payment.operation_type == OrderPayment.OperationType.CHARGE
        ),
        ZERO,
    ).quantize(Decimal("0.01"))
    refund_total = sum(
        (
            payment.amount
            for payment in captured_payments
            if payment.operation_type == OrderPayment.OperationType.REFUND
        ),
        ZERO,
    ).quantize(Decimal("0.01"))
    return charge_total, refund_total


def _remaining_refundable_amount(order):
    charge_total, refund_total = _captured_payment_totals(order)
    return (charge_total - refund_total).quantize(Decimal("0.01"))


def _remaining_payable_amount(order):
    return max((order.total_amount - _remaining_refundable_amount(order)).quantize(Decimal("0.01")), ZERO)


def _excess_paid_amount(order):
    return max((_remaining_refundable_amount(order) - order.total_amount).quantize(Decimal("0.01")), ZERO)


def _resolve_payment_method(successful_charges):
    methods = {payment.payment_method for payment in successful_charges if payment.payment_method}
    if not methods:
        return ""
    if len(methods) == 1:
        return next(iter(methods))
    return CustomerOrder.PaymentMethod.MIXED


def _sync_order_payment_state(order):
    successful_charges = _successful_charge_payments(order)
    successful_refunds = _successful_refund_payments(order)
    charge_total, refund_total = _captured_payment_totals(order)
    net_paid = (charge_total - refund_total).quantize(Decimal("0.01"))
    latest_charge = successful_charges[0] if successful_charges else None
    latest_refund = successful_refunds[0] if successful_refunds else None
    resolved_payment_method = _resolve_payment_method(successful_charges)

    update_fields = []
    if order.payment_method != resolved_payment_method:
        order.payment_method = resolved_payment_method
        update_fields.append("payment_method")

    next_status = order.payment_status
    next_paid_at = order.paid_at
    next_refunded_at = order.refunded_at
    next_order_status = order.status

    if refund_total > ZERO and net_paid <= ZERO:
        next_status = CustomerOrder.PaymentStatus.REFUNDED
        if order.status in {
            CustomerOrder.Status.NEW,
            CustomerOrder.Status.PAID,
            CustomerOrder.Status.PREPARING,
            CustomerOrder.Status.READY,
        }:
            next_order_status = CustomerOrder.Status.CANCELLED
        next_paid_at = latest_charge.processed_at if latest_charge is not None else order.paid_at
        next_refunded_at = latest_refund.processed_at if latest_refund is not None else timezone.now()
    elif charge_total > ZERO and net_paid >= order.total_amount:
        next_status = CustomerOrder.PaymentStatus.PAID
        if order.status == CustomerOrder.Status.NEW:
            next_order_status = CustomerOrder.Status.PAID
        next_paid_at = latest_charge.processed_at if latest_charge is not None else timezone.now()
        next_refunded_at = None
    else:
        next_status = CustomerOrder.PaymentStatus.PENDING
        next_paid_at = None
        next_refunded_at = None

    if order.payment_status != next_status:
        order.payment_status = next_status
        update_fields.append("payment_status")
    if order.status != next_order_status:
        order.status = next_order_status
        update_fields.append("status")
    if order.paid_at != next_paid_at:
        order.paid_at = next_paid_at
        update_fields.append("paid_at")
    if order.refunded_at != next_refunded_at:
        order.refunded_at = next_refunded_at
        update_fields.append("refunded_at")

    if update_fields:
        order.save(update_fields=[*update_fields, "updated_at"])
    return order


@transaction.atomic
def process_order_payment(
    order,
    *,
    payment_method,
    amount=None,
    outcome=OrderPayment.Status.CAPTURED,
    actor=None,
    external_reference="",
    note="",
):
    actor_user = _user_or_none(actor)
    payment_method = str(payment_method or "")
    outcome = str(outcome or OrderPayment.Status.CAPTURED)

    if not payment_method:
        raise ValidationError("Укажите способ оплаты.")
    if order.status == CustomerOrder.Status.CANCELLED:
        raise ValidationError("Нельзя принять оплату по отмененному заказу.")
    if order.payment_status == CustomerOrder.PaymentStatus.REFUNDED:
        raise ValidationError("Нельзя принять оплату по заказу с возвратом.")

    remaining_amount = _remaining_payable_amount(order)
    if remaining_amount <= ZERO:
        raise ValidationError("Заказ уже полностью оплачен.")

    payment_amount = (
        remaining_amount
        if amount in (None, "")
        else Decimal(str(amount)).quantize(Decimal("0.01"))
    )
    if payment_amount <= ZERO:
        raise ValidationError("Сумма оплаты должна быть больше нуля.")
    if payment_amount > remaining_amount:
        raise ValidationError("Сумма оплаты превышает остаток по заказу.")

    payment = OrderPayment.objects.create(
        order=order,
        payment_method=payment_method,
        operation_type=OrderPayment.OperationType.CHARGE,
        amount=payment_amount,
        status=outcome,
        provider_code=_payment_provider_code(payment_method),
        external_reference=external_reference.strip() or _payment_reference(order, payment_method),
        note=note,
        processed_by=actor_user,
    )

    if payment.status == OrderPayment.Status.CAPTURED:
        _sync_order_payment_state(order)
        remaining_after_payment = _remaining_payable_amount(order)
        log_action(
            ActionLog.ActionType.ORDER_PAYMENT_CAPTURED,
            (
                f"По заказу {order.order_number} проведена оплата "
                f"{payment.amount} ₽ ({payment.get_payment_method_display()})."
            ),
            actor=actor,
            target=payment,
            metadata={
                "order_id": order.pk,
                "payment_id": payment.pk,
                "payment_number": payment.number,
                "payment_method": payment.payment_method,
                "amount": str(payment.amount),
                "remaining_amount": str(remaining_after_payment),
                "provider_code": payment.provider_code,
                "external_reference": payment.external_reference,
            },
        )
    else:
        result_label = payment.get_status_display().lower()
        log_action(
            ActionLog.ActionType.ORDER_PAYMENT_FAILED,
            (
                f"По заказу {order.order_number} зафиксирована неуспешная попытка оплаты "
                f"{payment.amount} ₽: {result_label}."
            ),
            actor=actor,
            target=payment,
            metadata={
                "order_id": order.pk,
                "payment_id": payment.pk,
                "payment_number": payment.number,
                "payment_method": payment.payment_method,
                "status": payment.status,
                "amount": str(payment.amount),
                "provider_code": payment.provider_code,
                "external_reference": payment.external_reference,
            },
        )

    return payment


@transaction.atomic
def process_order_refund(order, *, actor=None, amount=None, external_reference="", note=""):
    actor_user = _user_or_none(actor)
    charge = (
        order.payments.filter(
            operation_type=OrderPayment.OperationType.CHARGE,
            status=OrderPayment.Status.CAPTURED,
        )
        .order_by("-processed_at", "-id")
        .first()
    )
    if charge is None:
        raise ValidationError("Для заказа не найдена успешная операция оплаты.")

    refundable_amount = _remaining_refundable_amount(order)
    if refundable_amount <= ZERO:
        raise ValidationError("Для заказа больше нет суммы, доступной для возврата.")

    refund_amount = (
        refundable_amount
        if amount is None
        else Decimal(str(amount)).quantize(Decimal("0.01"))
    )
    if refund_amount <= ZERO:
        raise ValidationError("Сумма возврата должна быть больше нуля.")
    if refund_amount > refundable_amount:
        raise ValidationError("Сумма возврата превышает доступный остаток по оплате.")

    payment_method = order.payment_method or charge.payment_method
    refund = OrderPayment.objects.create(
        order=order,
        payment_method=payment_method,
        operation_type=OrderPayment.OperationType.REFUND,
        amount=refund_amount,
        status=OrderPayment.Status.CAPTURED,
        provider_code=_payment_provider_code(payment_method),
        external_reference=external_reference.strip() or _refund_reference(order, payment_method),
        note=note,
        processed_by=actor_user,
    )
    _sync_order_payment_state(order)
    log_action(
        ActionLog.ActionType.ORDER_REFUND_CAPTURED,
        (
            f"По заказу {order.order_number} оформлен возврат "
            f"{refund_amount} ₽ ({order.get_payment_method_display()})."
        ),
        actor=actor,
        target=refund,
        metadata={
            "order_id": order.pk,
            "payment_id": refund.pk,
            "payment_number": refund.number,
            "payment_method": refund.payment_method,
            "amount": str(refund.amount),
            "provider_code": refund.provider_code,
            "external_reference": refund.external_reference,
            "operation_type": refund.operation_type,
        },
    )
    return refund


@transaction.atomic
def create_order(form_data, selected_items, *, source, mark_paid=False, actor=None):
    actor_user = _user_or_none(actor)
    payment_method = form_data.get("payment_method", "")
    order = CustomerOrder.objects.create(
        customer_name=form_data["customer_name"],
        phone=form_data.get("phone", ""),
        comment=form_data.get("comment", ""),
        source=source,
        created_by=actor_user,
    )

    for item, quantity in selected_items:
        order_item = CustomerOrderItem.objects.create(
            order=order,
            menu_item=item,
            menu_item_name=item.name,
            quantity=quantity,
            unit_price=item.price,
        )
        consumption_records = item.consume_ingredients(quantity)
        for record in consumption_records:
            record["order_item"] = order_item
        record_order_consumption(order, consumption_records, actor=actor)

    order.recalculate_totals(save=False)
    order.save(update_fields=["total_amount", "updated_at"])

    if mark_paid:
        process_order_payment(
            order,
            payment_method=payment_method or CustomerOrder.PaymentMethod.ONLINE,
            actor=actor,
            outcome=OrderPayment.Status.CAPTURED,
            note=(
                "Оплата проведена при оформлении публичного заказа."
                if source == CustomerOrder.Source.WEBSITE
                else "Оплата проведена сразу при создании заказа."
            ),
        )
    log_action(
        ActionLog.ActionType.ORDER_CREATED,
        f"Создан заказ {order.order_number} на сумму {order.total_amount} ₽.",
        actor=actor,
        target=order,
        metadata={
            "source": order.source,
            "status": order.status,
            "payment_status": order.payment_status,
            "payment_method": order.payment_method,
            "total_amount": str(order.total_amount),
            "created_by": actor_user.pk if actor_user else None,
        },
    )
    return order


def create_public_order(form_data, selected_items):
    return create_order(
        {**form_data, "payment_method": CustomerOrder.PaymentMethod.ONLINE},
        selected_items,
        source=CustomerOrder.Source.WEBSITE,
        mark_paid=True,
        actor=None,
    )


def create_backoffice_order(form_data, selected_items, *, actor=None):
    return create_order(
        form_data,
        selected_items,
        source=CustomerOrder.Source.BACKOFFICE,
        mark_paid=form_data.get("mark_as_paid", False),
        actor=actor,
    )


def _active_order_items(order):
    return [item for item in order.items.all() if item.active_quantity > 0]


def _line_adjustment_amount(order_item, quantity):
    return (order_item.unit_price * Decimal(str(quantity))).quantize(Decimal("0.01"))


@transaction.atomic
def cancel_order_item(order_item, *, quantity, actor=None, note=""):
    order = order_item.order
    quantity_to_cancel = int(quantity)
    if order.source != CustomerOrder.Source.BACKOFFICE:
        raise ValidationError("Частичную отмену через backoffice можно выполнить только для внутренних заказов.")
    if order.status == CustomerOrder.Status.CANCELLED:
        raise ValidationError("Заказ уже отменен.")
    if order.status not in {CustomerOrder.Status.NEW, CustomerOrder.Status.PAID}:
        raise ValidationError("Частично отменить позицию можно только до начала приготовления.")
    if quantity_to_cancel <= 0:
        raise ValidationError("Количество для отмены должно быть больше нуля.")
    if quantity_to_cancel > order_item.active_quantity:
        raise ValidationError("Нельзя отменить больше единиц, чем осталось активными в позиции.")

    restored_movements = restore_order_item_consumption(
        order_item,
        quantity=quantity_to_cancel,
        actor=actor,
        note=note
        or f"Возврат ингредиентов по частичной отмене позиции {order_item.menu_item_name} заказа {order.order_number}",
    )
    order_item.cancelled_quantity += quantity_to_cancel
    order_item.save(update_fields=["cancelled_quantity", "line_total"])

    refund = None
    cancelled_amount = _line_adjustment_amount(order_item, quantity_to_cancel)
    order.recalculate_totals(save=True)
    refund_amount = _excess_paid_amount(order)
    if refund_amount > ZERO:
        refund = process_order_refund(
            order,
            actor=actor,
            amount=refund_amount,
            note=note
            or (
                f"Частичная отмена позиции '{order_item.menu_item_name}' x{quantity_to_cancel} "
                f"по заказу {order.order_number}."
            ),
        )
    else:
        _sync_order_payment_state(order)

    if not _active_order_items(order) and order.payment_status == CustomerOrder.PaymentStatus.PENDING:
        order.status = CustomerOrder.Status.CANCELLED
        order.save(update_fields=["status", "updated_at"])

    restored_quantity = sum((movement.quantity for movement in restored_movements), ZERO).quantize(
        Decimal("0.01")
    )
    log_action(
        ActionLog.ActionType.ORDER_ITEM_CANCELLED,
        (
            f"По заказу {order.order_number} частично отменена позиция '{order_item.menu_item_name}' "
            f"x{quantity_to_cancel}. Возвращено ингредиентов: {restored_quantity}."
        ),
        actor=actor,
        target=order,
        metadata={
            "order_id": order.pk,
            "order_item_id": order_item.pk,
            "menu_item_name": order_item.menu_item_name,
            "cancelled_quantity": quantity_to_cancel,
            "cancelled_amount": str(cancelled_amount),
            "payment_status": order.payment_status,
            "restored_movements_count": len(restored_movements),
            "refund_payment_id": refund.pk if refund else None,
        },
    )
    return order, order_item, restored_movements, refund


@transaction.atomic
def refund_order_item(
    order_item,
    *,
    quantity,
    actor=None,
    external_reference="",
    note="",
):
    order = order_item.order
    quantity_to_refund = int(quantity)
    if order.source != CustomerOrder.Source.BACKOFFICE:
        raise ValidationError("Частичный возврат через backoffice можно выполнить только для внутренних заказов.")
    if order.payment_status != CustomerOrder.PaymentStatus.PAID:
        raise ValidationError("Частичный возврат можно оформить только по оплаченному заказу.")
    if order.status == CustomerOrder.Status.CANCELLED:
        raise ValidationError("По отмененному заказу частичный возврат недоступен.")
    if quantity_to_refund <= 0:
        raise ValidationError("Количество для возврата должно быть больше нуля.")
    if quantity_to_refund > order_item.active_quantity:
        raise ValidationError("Нельзя вернуть больше единиц, чем осталось активными в позиции.")

    refund_amount = _line_adjustment_amount(order_item, quantity_to_refund)
    order_item.refunded_quantity += quantity_to_refund
    order_item.save(update_fields=["refunded_quantity", "line_total"])
    order.recalculate_totals(save=True)
    refund = process_order_refund(
        order,
        actor=actor,
        amount=refund_amount,
        external_reference=external_reference,
        note=note
        or (
            f"Частичный возврат позиции '{order_item.menu_item_name}' x{quantity_to_refund} "
            f"по заказу {order.order_number}."
        ),
    )
    log_action(
        ActionLog.ActionType.ORDER_ITEM_REFUNDED,
        (
            f"По заказу {order.order_number} оформлен частичный возврат позиции "
            f"'{order_item.menu_item_name}' x{quantity_to_refund} на {refund_amount} ₽."
        ),
        actor=actor,
        target=order,
        metadata={
            "order_id": order.pk,
            "order_item_id": order_item.pk,
            "menu_item_name": order_item.menu_item_name,
            "refunded_quantity": quantity_to_refund,
            "refund_amount": str(refund_amount),
            "refund_payment_id": refund.pk,
        },
    )
    return order, order_item, refund


@transaction.atomic
def refund_order(order, *, actor=None, external_reference="", note=""):
    if order.source != CustomerOrder.Source.BACKOFFICE:
        raise ValidationError("Возврат через backoffice можно оформить только для внутренних заказов.")
    if order.payment_status != CustomerOrder.PaymentStatus.PAID:
        raise ValidationError("Возврат можно оформить только по оплаченному заказу.")

    active_items = _active_order_items(order)
    if not active_items:
        raise ValidationError("В заказе не осталось активных позиций для возврата.")

    refund_amount = sum(
        (_line_adjustment_amount(item, item.active_quantity) for item in active_items),
        ZERO,
    ).quantize(Decimal("0.01"))
    for item in active_items:
        item.refunded_quantity += item.active_quantity
        item.save(update_fields=["refunded_quantity", "line_total"])
    order.recalculate_totals(save=True)
    return process_order_refund(
        order,
        actor=actor,
        amount=refund_amount,
        external_reference=external_reference,
        note=note or f"Полный возврат остатка по заказу {order.order_number}.",
    )


@transaction.atomic
def cancel_order(order, *, actor=None):
    if order.source != CustomerOrder.Source.BACKOFFICE:
        raise ValidationError("Отмену через backoffice можно выполнить только для внутренних заказов.")
    if order.status == CustomerOrder.Status.CANCELLED:
        raise ValidationError("Заказ уже отменен.")
    if order.status not in {CustomerOrder.Status.NEW, CustomerOrder.Status.PAID}:
        raise ValidationError("Отменить можно только заказ до начала приготовления.")

    active_items = _active_order_items(order)
    if not active_items:
        raise ValidationError("В заказе не осталось активных позиций для отмены.")

    restored_movements = []
    for order_item in active_items:
        restored_movements.extend(
            restore_order_item_consumption(
                order_item,
                quantity=order_item.active_quantity,
                actor=actor,
                note=f"Возврат ингредиентов по отмене заказа {order.order_number}",
            )
        )
        order_item.cancelled_quantity += order_item.active_quantity
        order_item.save(update_fields=["cancelled_quantity", "line_total"])

    order.recalculate_totals(save=True)
    refund = None
    refund_amount = _excess_paid_amount(order)
    if refund_amount > ZERO:
        refund = process_order_refund(
            order,
            actor=actor,
            amount=refund_amount,
            note="Возврат оформлен при отмене заказа до начала приготовления.",
        )
    else:
        _sync_order_payment_state(order)
        order.status = CustomerOrder.Status.CANCELLED
        order.save(update_fields=["status", "updated_at"])

    restored_quantity = sum((movement.quantity for movement in restored_movements), ZERO).quantize(
        Decimal("0.01")
    )
    log_action(
        ActionLog.ActionType.ORDER_CANCELLED,
        (
            f"Заказ {order.order_number} отменен до начала приготовления. "
            f"Возвращено ингредиентов: {restored_quantity}."
        ),
        actor=actor,
        target=order,
        metadata={
            "order_id": order.pk,
            "status": order.status,
            "payment_status": order.payment_status,
            "restored_movements_count": len(restored_movements),
            "restored_quantity": str(restored_quantity),
            "refund_payment_id": refund.pk if refund else None,
        },
    )
    return order, restored_movements, refund


@transaction.atomic
def transition_order_status(order, new_status, *, actor=None, payment_method=None):
    new_status = str(new_status)
    allowed_statuses = ORDER_STATUS_TRANSITIONS.get(order.status, set())
    if new_status not in allowed_statuses:
        raise ValidationError("Недопустимый переход статуса для этого заказа.")

    previous_status = order.status
    actor_user = _user_or_none(actor)
    if new_status == CustomerOrder.Status.PAID:
        resolved_payment_method = payment_method or order.payment_method
        process_order_payment(
            order,
            payment_method=resolved_payment_method,
            actor=actor,
            outcome=OrderPayment.Status.CAPTURED,
            note="Оплата подтверждена через переход статуса заказа.",
        )
    else:
        order.status = new_status
        update_fields = ["status", "updated_at"]
        if actor_user and new_status in {
            CustomerOrder.Status.PREPARING,
            CustomerOrder.Status.READY,
            CustomerOrder.Status.COMPLETED,
        }:
            order.kitchen_actor = actor_user
            update_fields.append("kitchen_actor")
        order.save(update_fields=update_fields)

    log_action(
        ActionLog.ActionType.ORDER_STATUS_CHANGED,
        (
            f"Заказ {order.order_number} переведен из статуса "
            f"'{CustomerOrder.Status(previous_status).label}' в '{order.get_status_display()}'."
        ),
        actor=actor,
        target=order,
        metadata={
            "from_status": previous_status,
            "to_status": order.status,
            "payment_method": order.payment_method,
            "kitchen_actor_id": order.kitchen_actor_id,
        },
    )
    return order
