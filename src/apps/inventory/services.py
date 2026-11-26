from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.core.audit import log_action
from apps.core.models import ActionLog
from apps.inventory.models import (
    PurchaseOrder,
    PurchaseOrderItem,
    StockBatch,
    StockMovement,
    StocktakeLine,
    StocktakeSession,
    Supplier,
)


def _user_or_none(actor):
    return actor if actor is not None and getattr(actor, "is_authenticated", False) else None


def record_stock_receipt(batch, *, actor=None):
    movement = StockMovement.objects.create(
        ingredient=batch.ingredient,
        batch=batch,
        created_by=_user_or_none(actor),
        movement_type=StockMovement.MovementType.RECEIPT,
        quantity=batch.quantity_received,
        note=batch.notes,
    )
    log_action(
        ActionLog.ActionType.STOCK_RECEIPT,
        (
            f"Оприходована партия '{batch.batch_code or 'без кода'}' "
            f"по ингредиенту '{batch.ingredient.name}' на {batch.quantity_received} "
            f"{batch.ingredient.get_unit_display()}."
        ),
        actor=actor,
        target=batch,
        metadata={
            "ingredient_id": batch.ingredient_id,
            "batch_id": batch.pk,
            "quantity": str(batch.quantity_received),
            "expires_at": batch.expires_at.isoformat(),
        },
    )
    return movement


def record_order_consumption(order, consumption_records, *, actor=None):
    created_by = _user_or_none(actor)
    movements = []
    for record in consumption_records:
        for batch, deduction in record["deductions"]:
            movements.append(
                StockMovement.objects.create(
                    ingredient=record["ingredient"],
                    batch=batch,
                    order=order,
                    order_item=record.get("order_item"),
                    created_by=created_by,
                    movement_type=StockMovement.MovementType.PRODUCTION,
                    quantity=deduction,
                    note=(
                        f"Заказ {order.order_number}: {record['menu_item_name']} x {record['portions']}"
                    ),
                )
            )
    return movements


def restore_order_item_consumption(order_item, *, quantity, actor=None, note=""):
    requested_quantity = Decimal(str(quantity))
    if requested_quantity <= Decimal("0.00"):
        return []

    created_by = _user_or_none(actor)
    movements = []
    production_movements = list(
        order_item.stock_movements.select_related("ingredient", "batch", "order")
        .filter(movement_type=StockMovement.MovementType.PRODUCTION)
        .order_by("created_at", "id")
    )
    if not production_movements:
        return movements

    line_quantity = Decimal(str(order_item.quantity))
    if line_quantity <= Decimal("0.00"):
        return movements

    for movement in production_movements:
        target_quantity = (movement.quantity * requested_quantity / line_quantity).quantize(Decimal("0.01"))
        already_returned = sum(
            (
                returned.quantity
                for returned in order_item.stock_movements.filter(
                    movement_type=StockMovement.MovementType.ORDER_RETURN,
                    ingredient=movement.ingredient,
                    batch=movement.batch,
                )
            ),
            Decimal("0.00"),
        )
        remaining_returnable = (movement.quantity - already_returned).quantize(Decimal("0.01"))
        if remaining_returnable <= Decimal("0.00"):
            continue

        restore_quantity = min(target_quantity, remaining_returnable).quantize(Decimal("0.01"))
        if restore_quantity <= Decimal("0.00"):
            continue
        if movement.batch_id:
            movement.batch.quantity_remaining += restore_quantity
            movement.batch.save(update_fields=["quantity_remaining"])
        movements.append(
            StockMovement.objects.create(
                ingredient=movement.ingredient,
                batch=movement.batch,
                order=movement.order,
                order_item=order_item,
                created_by=created_by,
                movement_type=StockMovement.MovementType.ORDER_RETURN,
                quantity=restore_quantity,
                note=note or f"Корректировка позиции заказа {movement.order.order_number}",
            )
        )
    return movements


def restore_order_consumption(order, *, actor=None, note=""):
    created_by = _user_or_none(actor)
    movements = []
    production_movements = list(
        order.stock_movements.select_related("ingredient", "batch")
        .filter(movement_type=StockMovement.MovementType.PRODUCTION)
        .order_by("created_at", "id")
    )
    for movement in production_movements:
        if movement.batch_id:
            movement.batch.quantity_remaining += movement.quantity
            movement.batch.save(update_fields=["quantity_remaining"])
        movements.append(
            StockMovement.objects.create(
                ingredient=movement.ingredient,
                batch=movement.batch,
                order=order,
                created_by=created_by,
                movement_type=StockMovement.MovementType.ORDER_RETURN,
                quantity=movement.quantity,
                note=note or f"Отмена заказа {order.order_number}",
            )
        )
    return movements


def write_off_ingredient(ingredient, quantity, reason, *, actor=None, note=""):
    quantity_decimal = Decimal(str(quantity))
    deductions = ingredient.write_off(
        quantity_decimal,
        expired_only=reason == StockMovement.MovementType.EXPIRY,
    )
    created_by = _user_or_none(actor)
    movements = []
    for batch, deduction in deductions:
        movements.append(
            StockMovement.objects.create(
                ingredient=ingredient,
                batch=batch,
                created_by=created_by,
                movement_type=reason,
                quantity=deduction,
                note=note,
            )
        )

    log_action(
        ActionLog.ActionType.STOCK_WRITEOFF,
        (
            f"Списано {quantity_decimal} {ingredient.get_unit_display()} ингредиента "
            f"'{ingredient.name}' по причине '{StockMovement.MovementType(reason).label}'."
        ),
        actor=actor,
        target=ingredient,
        metadata={
            "ingredient_id": ingredient.pk,
            "quantity": str(quantity_decimal),
            "reason": reason,
            "note": note,
        },
    )
    return movements


@transaction.atomic
def create_supplier(form_data, *, actor=None):
    supplier = Supplier.objects.create(**form_data)
    log_action(
        ActionLog.ActionType.SUPPLIER_CREATED,
        f"Добавлен поставщик '{supplier.name}'.",
        actor=actor,
        target=supplier,
        metadata={
            "supplier_id": supplier.pk,
            "lead_time_days": supplier.lead_time_days,
        },
    )
    return supplier


@transaction.atomic
def create_purchase_order(form_data, selected_items, *, actor=None):
    purchase_order = PurchaseOrder.objects.create(
        supplier=form_data["supplier"],
        created_by=_user_or_none(actor),
        expected_for=form_data.get("expected_for"),
        comment=form_data.get("comment", ""),
    )
    for ingredient, quantity in selected_items:
        PurchaseOrderItem.objects.create(
            purchase_order=purchase_order,
            ingredient=ingredient,
            quantity=quantity,
        )

    log_action(
        ActionLog.ActionType.PURCHASE_ORDER_CREATED,
        (
            f"Сформирован заказ поставщику {purchase_order.number} "
            f"для '{purchase_order.supplier.name}' на {purchase_order.positions_count} поз."
        ),
        actor=actor,
        target=purchase_order,
        metadata={
            "purchase_order_id": purchase_order.pk,
            "supplier_id": purchase_order.supplier_id,
            "positions_count": purchase_order.positions_count,
            "total_quantity": str(purchase_order.total_quantity),
        },
    )
    return purchase_order


@transaction.atomic
def receive_purchase_order(purchase_order, *, actor=None):
    if purchase_order.status != PurchaseOrder.Status.PENDING:
        raise ValidationError("Этот заказ поставщику уже обработан.")

    received_at = timezone.now()
    expires_on = timezone.localdate()
    created_batches = []

    for item in purchase_order.items.select_related("ingredient").all():
        batch = StockBatch.objects.create(
            ingredient=item.ingredient,
            batch_code=f"{purchase_order.number}-{item.ingredient_id}",
            supplier=purchase_order.supplier.name,
            quantity_received=item.quantity,
            quantity_remaining=item.quantity,
            expires_at=expires_on + timedelta(days=item.ingredient.shelf_life_days),
            notes=f"Поставка по заказу {purchase_order.number}",
        )
        created_batches.append(batch)
        record_stock_receipt(batch, actor=actor)

    purchase_order.status = PurchaseOrder.Status.RECEIVED
    purchase_order.received_at = received_at
    purchase_order.save(update_fields=["status", "received_at", "updated_at"])

    log_action(
        ActionLog.ActionType.PURCHASE_ORDER_RECEIVED,
        (
            f"Заказ поставщику {purchase_order.number} принят на склад. "
            f"Создано партий: {len(created_batches)}."
        ),
        actor=actor,
        target=purchase_order,
        metadata={
            "purchase_order_id": purchase_order.pk,
            "batches_count": len(created_batches),
        },
    )
    return created_batches


def _create_stocktake_surplus_batch(session, ingredient, quantity, *, note=""):
    supplier_name = ingredient.preferred_supplier.name if ingredient.preferred_supplier else ""
    return StockBatch.objects.create(
        ingredient=ingredient,
        batch_code=f"{session.number}-{ingredient.pk}",
        supplier=supplier_name,
        quantity_received=quantity,
        quantity_remaining=quantity,
        expires_at=timezone.localdate() + timedelta(days=ingredient.shelf_life_days),
        notes=note or f"Излишек по инвентаризации {session.number}",
    )


@transaction.atomic
def complete_stocktake(comment, counted_items, *, actor=None, is_shift_close=False):
    session = StocktakeSession.objects.create(
        created_by=_user_or_none(actor),
        is_shift_close=is_shift_close,
        comment=comment,
    )
    created_by = _user_or_none(actor)
    shortage_lines_count = 0
    surplus_lines_count = 0
    affected_ingredients = 0

    for item in counted_items:
        ingredient = item["ingredient"]
        expected_quantity = Decimal(str(item["expected_quantity"]))
        actual_quantity = Decimal(str(item["actual_quantity"]))
        discrepancy_reason = item.get("discrepancy_reason", StocktakeLine.DiscrepancyReason.MATCH)
        note = item.get("note", "")
        line = StocktakeLine.objects.create(
            session=session,
            ingredient=ingredient,
            expected_quantity=expected_quantity,
            actual_quantity=actual_quantity,
            discrepancy_reason=discrepancy_reason,
            note=note,
        )

        difference = line.difference_quantity
        if difference == Decimal("0.00"):
            continue

        affected_ingredients += 1
        reason_label = line.get_discrepancy_reason_display()
        movement_note = reason_label
        if note:
            movement_note = f"{reason_label}. {note}"
        movement_note = f"Инвентаризация {session.number}: {movement_note}"

        if difference < Decimal("0.00"):
            shortage_lines_count += 1
            deductions = ingredient.write_off(abs(difference))
            for batch, deduction in deductions:
                StockMovement.objects.create(
                    ingredient=ingredient,
                    batch=batch,
                    created_by=created_by,
                    movement_type=StockMovement.MovementType.STOCKTAKE_SHORTAGE,
                    quantity=deduction,
                    note=movement_note,
                )
            continue

        surplus_lines_count += 1
        batch = _create_stocktake_surplus_batch(
            session,
            ingredient,
            difference,
            note=note,
        )
        StockMovement.objects.create(
            ingredient=ingredient,
            batch=batch,
            created_by=created_by,
            movement_type=StockMovement.MovementType.STOCKTAKE_SURPLUS,
            quantity=difference,
            note=movement_note,
        )

    log_action(
        ActionLog.ActionType.STOCKTAKE_COMPLETED,
        (
            f"Проведена инвентаризация {session.number}. "
            f"Расхождения по {affected_ingredients} ингредиентам: "
            f"недостача {shortage_lines_count}, излишек {surplus_lines_count}."
        ),
        actor=actor,
        target=session,
        metadata={
            "session_id": session.pk,
            "session_number": session.number,
            "lines_count": len(counted_items),
            "affected_ingredients": affected_ingredients,
            "shortage_lines_count": shortage_lines_count,
            "surplus_lines_count": surplus_lines_count,
            "is_shift_close": is_shift_close,
        },
    )
    return session
