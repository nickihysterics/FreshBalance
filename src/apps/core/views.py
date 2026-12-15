import csv
import json
import time
from datetime import timedelta
from decimal import Decimal
from io import BytesIO
from urllib.parse import urlencode

import qrcode
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Prefetch, Q, Sum
from django.http import HttpResponse, JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from qrcode.image.svg import SvgPathImage

from apps.core.audit import log_action
from apps.core.backoffice_alerts import (
    build_backoffice_alerts_context,
    build_backoffice_notifications_center_context,
)
from apps.core.forms import (
    NotificationCenterFilterForm,
    NotificationPresetForm,
    ReportFilterForm,
    ShiftCashOperationForm,
    ShiftCloseForm,
    ShiftOpenForm,
)
from apps.core.healthchecks import build_liveness_report, build_readiness_report
from apps.core.models import (
    ActionLog,
    BackofficeAlertAcknowledgement,
    BackofficeNotificationPreset,
    ShiftCashOperation,
    ShiftClosure,
    ShiftSession,
)
from apps.inventory.forms import (
    IngredientCatalogForm,
    PurchaseOrderForm,
    StockReceiptForm,
    StocktakeForm,
    StockWriteOffForm,
    SupplierForm,
)
from apps.inventory.models import (
    Ingredient,
    PurchaseOrder,
    StockBatch,
    StockMovement,
    StocktakeSession,
    Supplier,
)
from apps.inventory.services import (
    complete_stocktake,
    create_purchase_order,
    create_supplier,
    receive_purchase_order,
    record_stock_receipt,
    write_off_ingredient,
)
from apps.menu.forms import MenuCategoryForm, MenuItemForm, RecipeItemForm
from apps.menu.models import MenuCategory, MenuItem, RecipeItem
from apps.orders.forms import (
    BackofficeOrderForm,
    BackofficeOrderItemCancelForm,
    BackofficeOrderItemRefundForm,
    BackofficeOrderPaymentForm,
    BackofficeOrderRefundForm,
    PublicOrderForm,
)
from apps.orders.models import CustomerOrder, CustomerOrderItem, OrderPayment
from apps.orders.public_status import (
    build_public_order_attention as _build_public_order_attention,
)
from apps.orders.public_status import (
    build_public_order_customer_action as _build_public_order_customer_action,
)
from apps.orders.public_status import (
    build_public_order_journey as _build_public_order_journey,
)
from apps.orders.public_status import (
    build_public_order_status_response as _build_public_order_status_response,
)
from apps.orders.public_status import (
    get_public_order_status_order,
)
from apps.orders.public_status import (
    normalize_public_order_number as _normalize_order_number,
)
from apps.orders.services import (
    cancel_order,
    cancel_order_item,
    create_backoffice_order,
    create_public_order,
    parse_order_selection,
    parse_public_order_selection,
    process_order_payment,
    refund_order,
    refund_order_item,
    transition_order_status,
)
from apps.staff.access import (
    BACKOFFICE_ALERT_ROLES,
    INVENTORY_ROLES,
    KITCHEN_ROLES,
    MENU_ROLES,
    ORDER_DESK_ROLES,
    OVERVIEW_ROLES,
    PROCUREMENT_ROLES,
    REPORTING_ROLES,
    SHIFT_CLOSE_ROLES,
    SHIFT_OPEN_ROLES,
    STOCKTAKE_ROLES,
    get_backoffice_sections_for_user,
    get_default_backoffice_url,
    get_role_label,
    role_required,
    user_has_any_role,
    user_has_backoffice_access,
)


def _roles_overview():
    return [
        {
            "name": "Директор",
            "focus": "Выручка, аналитика, развитие меню и контроль экономики.",
        },
        {
            "name": "Управляющий",
            "focus": "Контроль ассортимента, закупок, стоп-листа и работы смены.",
        },
        {
            "name": "Менеджер",
            "focus": "Оформление поставок, приемка партий, списания и сопровождение заказов.",
        },
        {
            "name": "Бариста",
            "focus": "Приготовление, смена статусов заказа и контроль доступности ингредиентов.",
        },
        {
            "name": "Официант",
            "focus": "Создание заказа, общение с гостем и выдача номера заказа.",
        },
    ]


def _module_overview():
    return [
        {
            "title": "Карта меню",
            "text": "Позиции, категории, цена, выход порции и публикация на публичной витрине.",
        },
        {
            "title": "Технологические карты",
            "text": "Состав блюда по ингредиентам, расчет калорий и автоматическое списание.",
        },
        {
            "title": "Склад и партии",
            "text": "Приход, остатки, срок годности, минимальный запас и FEFO-списание.",
        },
        {
            "title": "Стоп-лист",
            "text": "Автоматическая блокировка позиции, если ингредиента не хватает или партия просрочена.",
        },
    ]


def _public_menu():
    items_queryset = (
        MenuItem.objects.filter(is_published=True)
        .select_related("category")
        .prefetch_related("recipe_items__ingredient__batches")
        .order_by("sort_order", "name")
    )
    categories = list(
        MenuCategory.objects.filter(is_active=True)
        .order_by("sort_order", "name")
        .prefetch_related(Prefetch("items", queryset=items_queryset))
    )

    menu_items = []
    for category in categories:
        category.public_items = list(category.items.all())
        menu_items.extend(category.public_items)

    return categories, menu_items


def _menu_catalog():
    items_queryset = (
        MenuItem.objects.select_related("category")
        .prefetch_related("recipe_items__ingredient__batches")
        .order_by("sort_order", "name")
    )
    categories = list(
        MenuCategory.objects.order_by("sort_order", "name").prefetch_related(
            Prefetch("items", queryset=items_queryset)
        )
    )

    menu_items = []
    for category in categories:
        category.catalog_items = list(category.items.all())
        category.stop_list_count = sum(1 for item in category.catalog_items if item.is_on_stop_list)
        category.published_count = sum(1 for item in category.catalog_items if item.is_published)
        for item in category.catalog_items:
            item.recipe_card = item._recipe_items_list()
        menu_items.extend(category.catalog_items)

    return categories, menu_items


def _menu_catalog_metrics(categories, menu_items):
    total_recipe_rows = sum(len(item.recipe_card) for item in menu_items)
    recipe_ready_count = sum(1 for item in menu_items if item.recipe_card)
    return {
        "categories_count": len(categories),
        "menu_positions_count": len(menu_items),
        "ingredients_count": Ingredient.objects.count(),
        "published_positions_count": sum(1 for item in menu_items if item.is_published),
        "featured_positions_count": sum(1 for item in menu_items if item.is_featured),
        "manual_stop_positions_count": sum(1 for item in menu_items if item.manual_stop_list),
        "stop_list_positions_count": sum(1 for item in menu_items if item.is_on_stop_list),
        "recipe_ready_count": recipe_ready_count,
        "recipe_missing_count": len(menu_items) - recipe_ready_count,
        "total_recipe_rows": total_recipe_rows,
    }


def _selected_object(queryset, raw_value):
    try:
        return queryset.filter(pk=int(raw_value)).first()
    except (TypeError, ValueError):
        return None


def _resolve_menu_management_selection(request):
    selected_category = _selected_object(
        MenuCategory.objects.all(),
        request.GET.get("category") or request.POST.get("category_id") or request.POST.get("item-category"),
    )
    selected_menu_item = _selected_object(
        MenuItem.objects.select_related("category"),
        request.GET.get("item") or request.POST.get("item_id") or request.POST.get("recipe-menu_item"),
    )
    selected_ingredient = _selected_object(
        Ingredient.objects.select_related("preferred_supplier").prefetch_related("batches"),
        request.GET.get("ingredient") or request.POST.get("ingredient_id") or request.POST.get("recipe-ingredient"),
    )
    selected_recipe_item = _selected_object(
        RecipeItem.objects.select_related("menu_item__category", "ingredient"),
        request.GET.get("recipe") or request.POST.get("recipe_id"),
    )

    if selected_recipe_item and not selected_menu_item:
        selected_menu_item = selected_recipe_item.menu_item
    if selected_menu_item and not selected_category:
        selected_category = selected_menu_item.category
    if selected_recipe_item and not selected_ingredient:
        selected_ingredient = selected_recipe_item.ingredient

    return selected_category, selected_menu_item, selected_ingredient, selected_recipe_item


def _menu_management_url(*, category=None, item=None, ingredient=None, recipe=None):
    query = {}
    if category is not None:
        query["category"] = category.pk if hasattr(category, "pk") else category
    if item is not None:
        query["item"] = item.pk if hasattr(item, "pk") else item
    if ingredient is not None:
        query["ingredient"] = ingredient.pk if hasattr(ingredient, "pk") else ingredient
    if recipe is not None:
        query["recipe"] = recipe.pk if hasattr(recipe, "pk") else recipe

    url = reverse("backoffice_menu")
    if query:
        url = f"{url}?{urlencode(query)}"
    return url


def _build_menu_management_forms(
    *,
    request,
    action,
    selected_category,
    selected_menu_item,
    selected_ingredient,
    selected_recipe_item,
):
    category_form = MenuCategoryForm(
        request.POST if action == "save_category" else None,
        instance=selected_category,
        prefix="category",
    )
    ingredient_form = IngredientCatalogForm(
        request.POST if action == "save_ingredient" else None,
        instance=selected_ingredient,
        prefix="ingredient",
    )
    menu_item_form = MenuItemForm(
        request.POST if action == "save_menu_item" else None,
        instance=selected_menu_item,
        prefix="item",
    )
    recipe_item_form = RecipeItemForm(
        request.POST if action == "save_recipe_item" else None,
        instance=selected_recipe_item,
        prefix="recipe",
    )

    if not category_form.is_bound and selected_category is None:
        category_form.fields["sort_order"].initial = MenuCategory.objects.count() * 10

    if not ingredient_form.is_bound:
        ingredient_form.fields["shelf_life_days"].initial = 3
        ingredient_form.fields["is_active"].initial = True

    if not menu_item_form.is_bound:
        if selected_category is not None:
            menu_item_form.fields["category"].initial = selected_category
        menu_item_form.fields["is_published"].initial = True
        menu_item_form.fields["preparation_time_minutes"].initial = 10

    if not recipe_item_form.is_bound:
        if selected_menu_item is not None:
            recipe_item_form.fields["menu_item"].initial = selected_menu_item
        if selected_ingredient is not None:
            recipe_item_form.fields["ingredient"].initial = selected_ingredient

    return category_form, ingredient_form, menu_item_form, recipe_item_form


def _count_related(manager):
    return manager.count()


def _build_blockers(rows):
    return [
        {
            "label": label,
            "count": count,
        }
        for label, count in rows
        if count
    ]


def _category_lifecycle_state(category):
    if category is None:
        return {"can_delete": False, "blockers": [], "items_count": 0}

    items_count = _count_related(category.items)
    blockers = _build_blockers([("позиции меню", items_count)])
    return {
        "can_delete": not blockers,
        "blockers": blockers,
        "items_count": items_count,
    }


def _menu_item_lifecycle_state(menu_item):
    if menu_item is None:
        return {"can_delete": False, "blockers": [], "order_items_count": 0, "recipe_rows_count": 0}

    order_items_count = _count_related(menu_item.order_items)
    recipe_rows_count = _count_related(menu_item.recipe_items)
    blockers = _build_blockers([("строки заказов", order_items_count)])
    return {
        "can_delete": not blockers,
        "blockers": blockers,
        "order_items_count": order_items_count,
        "recipe_rows_count": recipe_rows_count,
    }


def _ingredient_lifecycle_state(ingredient):
    if ingredient is None:
        return {
            "can_delete": False,
            "blockers": [],
            "recipe_items_count": 0,
            "batches_count": 0,
            "movements_count": 0,
            "purchase_order_items_count": 0,
            "stocktake_lines_count": 0,
        }

    recipe_items_count = _count_related(ingredient.recipe_items)
    batches_count = _count_related(ingredient.batches)
    movements_count = _count_related(ingredient.movements)
    purchase_order_items_count = _count_related(ingredient.purchase_order_items)
    stocktake_lines_count = _count_related(ingredient.stocktake_lines)
    blockers = _build_blockers(
        [
            ("строки техкарт", recipe_items_count),
            ("партии", batches_count),
            ("движения склада", movements_count),
            ("строки заказов поставщику", purchase_order_items_count),
            ("строки инвентаризации", stocktake_lines_count),
        ]
    )
    return {
        "can_delete": not blockers,
        "blockers": blockers,
        "recipe_items_count": recipe_items_count,
        "batches_count": batches_count,
        "movements_count": movements_count,
        "purchase_order_items_count": purchase_order_items_count,
        "stocktake_lines_count": stocktake_lines_count,
    }


def _format_blockers_text(blockers):
    return ", ".join(f"{row['label']}: {row['count']}" for row in blockers)


@transaction.atomic
def _archive_category(category, *, actor):
    if category.is_active:
        category.is_active = False
        category.save(update_fields=["is_active"])
    log_action(
        ActionLog.ActionType.CATALOG_ARCHIVED,
        f"Категория меню '{category.name}' архивирована.",
        actor=actor,
        target=category,
        metadata={"entity": "menu_category"},
    )


@transaction.atomic
def _restore_category(category, *, actor):
    if not category.is_active:
        category.is_active = True
        category.save(update_fields=["is_active"])
    log_action(
        ActionLog.ActionType.CATALOG_RESTORED,
        f"Категория меню '{category.name}' восстановлена.",
        actor=actor,
        target=category,
        metadata={"entity": "menu_category"},
    )


@transaction.atomic
def _delete_category(category, *, actor):
    category_name = category.name
    category_id = category.pk
    category.delete()
    log_action(
        ActionLog.ActionType.CATALOG_DELETED,
        f"Категория меню '{category_name}' удалена.",
        actor=actor,
        target=None,
        metadata={"entity": "menu_category", "category_id": category_id, "name": category_name},
    )


@transaction.atomic
def _archive_menu_item(menu_item, *, actor):
    if menu_item.is_published or menu_item.is_featured:
        menu_item.is_published = False
        menu_item.is_featured = False
        menu_item.save(update_fields=["is_published", "is_featured"])
    log_action(
        ActionLog.ActionType.CATALOG_ARCHIVED,
        f"Позиция меню '{menu_item.name}' снята с публикации.",
        actor=actor,
        target=menu_item,
        metadata={"entity": "menu_item"},
    )


@transaction.atomic
def _restore_menu_item(menu_item, *, actor):
    if not menu_item.is_published:
        menu_item.is_published = True
        menu_item.save(update_fields=["is_published"])
    log_action(
        ActionLog.ActionType.CATALOG_RESTORED,
        f"Позиция меню '{menu_item.name}' снова опубликована.",
        actor=actor,
        target=menu_item,
        metadata={"entity": "menu_item"},
    )


@transaction.atomic
def _delete_menu_item(menu_item, *, actor):
    menu_item_name = menu_item.name
    menu_item_id = menu_item.pk
    menu_item.delete()
    log_action(
        ActionLog.ActionType.CATALOG_DELETED,
        f"Позиция меню '{menu_item_name}' удалена.",
        actor=actor,
        target=None,
        metadata={"entity": "menu_item", "menu_item_id": menu_item_id, "name": menu_item_name},
    )


@transaction.atomic
def _archive_ingredient(ingredient, *, actor):
    if ingredient.is_active:
        ingredient.is_active = False
        ingredient.save(update_fields=["is_active"])
    log_action(
        ActionLog.ActionType.CATALOG_ARCHIVED,
        f"Ингредиент '{ingredient.name}' архивирован.",
        actor=actor,
        target=ingredient,
        metadata={"entity": "ingredient"},
    )


@transaction.atomic
def _restore_ingredient(ingredient, *, actor):
    if not ingredient.is_active:
        ingredient.is_active = True
        ingredient.save(update_fields=["is_active"])
    log_action(
        ActionLog.ActionType.CATALOG_RESTORED,
        f"Ингредиент '{ingredient.name}' восстановлен.",
        actor=actor,
        target=ingredient,
        metadata={"entity": "ingredient"},
    )


@transaction.atomic
def _delete_ingredient(ingredient, *, actor):
    ingredient_name = ingredient.name
    ingredient_id = ingredient.pk
    ingredient.delete()
    log_action(
        ActionLog.ActionType.CATALOG_DELETED,
        f"Ингредиент '{ingredient_name}' удален.",
        actor=actor,
        target=None,
        metadata={"entity": "ingredient", "ingredient_id": ingredient_id, "name": ingredient_name},
    )


def _dashboard_metrics(menu_items):
    today = timezone.localdate()
    return {
        "ingredients_count": Ingredient.objects.count(),
        "orders_count": CustomerOrder.objects.count(),
        "available_items_count": sum(1 for item in menu_items if item.can_prepare()),
        "stop_list_count": sum(1 for item in menu_items if item.is_on_stop_list),
        "expiring_batches_count": StockBatch.objects.filter(
            quantity_remaining__gt=0,
            expires_at__gte=today,
            expires_at__lte=today + timedelta(days=2),
        ).count(),
    }


def _backoffice_navigation(user, active_key):
    items = []
    for section in get_backoffice_sections_for_user(user):
        items.append(
            {
                "key": section["key"],
                "label": section["label"],
                "url": reverse(section["url_name"]),
            }
        )
    for item in items:
        item["is_active"] = item["key"] == active_key
    return items


def _staff_ui_context(request):
    context = {
        "current_role_label": get_role_label(request.user),
    }
    if request.user.is_authenticated:
        context["staff_portal_url"] = get_default_backoffice_url(request.user)
    else:
        context["staff_portal_url"] = reverse("staff_login")
    return context


def _apply_selected_quantities(menu_items, payload=None, item_prefix="item_"):
    payload = payload or {}
    for item in menu_items:
        item.selected_quantity = payload.get(f"{item_prefix}{item.pk}", "").strip()


def _inventory_snapshot(limit=6):
    today = timezone.localdate()
    ingredients = list(Ingredient.objects.filter(is_active=True).prefetch_related("batches").order_by("name"))
    low_stock_ingredients = sorted(
        [ingredient for ingredient in ingredients if ingredient.is_below_min_stock],
        key=lambda ingredient: (ingredient.available_quantity, ingredient.name),
    )
    expiring_batches = list(
        StockBatch.objects.select_related("ingredient")
        .filter(quantity_remaining__gt=0, expires_at__gte=today)
        .order_by("expires_at", "ingredient__name")[:limit]
    )
    expired_batches = list(
        StockBatch.objects.select_related("ingredient")
        .filter(quantity_remaining__gt=0, expires_at__lt=today)
        .order_by("expires_at", "ingredient__name")[:limit]
    )
    recent_receipts = list(
        StockBatch.objects.select_related("ingredient").order_by("-received_at", "-id")[:limit]
    )
    recent_movements = list(
        StockMovement.objects.select_related("ingredient", "batch", "created_by", "order").order_by(
            "-created_at", "-id"
        )[:limit]
    )
    return {
        "ingredients": ingredients,
        "low_stock_ingredients": low_stock_ingredients,
        "expiring_batches": expiring_batches,
        "expired_batches": expired_batches,
        "recent_receipts": recent_receipts,
        "recent_movements": recent_movements,
    }


def _recent_orders(limit=6):
    payment_queryset = OrderPayment.objects.select_related("processed_by").order_by("-processed_at", "-id")
    orders = list(
        CustomerOrder.objects.select_related("created_by", "kitchen_actor")
        .prefetch_related("items", Prefetch("payments", queryset=payment_queryset))
        .order_by("-created_at")
        .all()[:limit]
    )
    return _attach_orders_payment_state(orders)


def _recent_action_logs(limit=6):
    return list(ActionLog.objects.select_related("actor").order_by("-created_at", "-id")[:limit])


def _recent_purchase_orders(limit=6):
    orders = (
        PurchaseOrder.objects.select_related("supplier", "created_by")
        .prefetch_related("items__ingredient")
        .order_by("status", "-created_at", "-id")
    )
    return list(orders[:limit])


def _recent_stocktakes(limit=6):
    sessions = (
        StocktakeSession.objects.select_related("created_by")
        .prefetch_related("lines__ingredient")
        .order_by("-applied_at", "-id")
    )
    return list(sessions[:limit])


def _recent_shift_closures(limit=6):
    closures = (
        ShiftClosure.objects.select_related("shift_session", "opened_by", "closed_by", "stocktake_session")
        .order_by("-closed_at", "-id")
    )
    return list(closures[:limit])


def _recent_shift_sessions(limit=6):
    sessions = (
        ShiftSession.objects.select_related("opened_by")
        .prefetch_related("assigned_staff__employee_profile", "cash_operations")
        .order_by("status", "-started_at", "-id")
    )
    return list(sessions[:limit])


def _recent_cash_operations(limit=6, *, shift_session=None):
    operations = (
        ShiftCashOperation.objects.select_related("shift_session", "created_by")
        .order_by("-created_at", "-id")
    )
    if shift_session is not None:
        operations = operations.filter(shift_session=shift_session)
    return list(operations[:limit])


def _staff_queryset():
    return (
        get_user_model()
        .objects.filter(employee_profile__is_active=True)
        .select_related("employee_profile")
        .order_by("employee_profile__role", "username")
    )


def _active_shift_sessions():
    return (
        ShiftSession.objects.filter(status=ShiftSession.Status.OPEN)
        .select_related("opened_by")
        .prefetch_related("assigned_staff__employee_profile", "cash_operations")
        .order_by("started_at", "id")
    )


def _staff_display_name(user):
    if user is None:
        return ""
    return user.get_full_name().strip() or user.get_username()


def _format_decimal_for_json(value):
    return str(Decimal(value).quantize(Decimal("0.01")))


def _cash_operation_sign(operation_type):
    return {
        ShiftCashOperation.OperationType.CASH_IN: Decimal("1.00"),
        ShiftCashOperation.OperationType.CASH_OUT: Decimal("-1.00"),
        ShiftCashOperation.OperationType.EXPENSE: Decimal("-1.00"),
    }.get(operation_type, Decimal("0.00"))


def _parse_local_datetime_or_default(raw_value, default_value):
    if not raw_value:
        return default_value

    parsed = parse_datetime(raw_value)
    if parsed is None:
        return default_value
    if timezone.is_naive(parsed):
        return timezone.make_aware(parsed, timezone.get_current_timezone())
    return timezone.localtime(parsed)


def _parse_decimal_or_none(raw_value):
    if raw_value in (None, ""):
        return None

    try:
        return Decimal(str(raw_value))
    except Exception:
        return None


def _build_assigned_staff_summary(users):
    summary = []
    for user in users:
        summary.append(
            {
                "user_id": user.pk,
                "username": user.get_username(),
                "name": _staff_display_name(user),
                "role_label": get_role_label(user),
            }
        )
    summary.sort(key=lambda row: (row["role_label"], row["name"], row["username"]))
    return summary


def _build_cash_operation_summary(operations):
    summary_map = {}
    incoming_total = Decimal("0.00")
    outgoing_total = Decimal("0.00")
    delta_total = Decimal("0.00")

    for operation in operations:
        sign = _cash_operation_sign(operation.operation_type)
        signed_amount = (operation.amount * sign).quantize(Decimal("0.01"))
        bucket = summary_map.setdefault(
            operation.operation_type,
            {
                "operation_type": operation.operation_type,
                "label": operation.get_operation_type_display(),
                "operations_count": 0,
                "incoming_total": Decimal("0.00"),
                "outgoing_total": Decimal("0.00"),
                "delta_total": Decimal("0.00"),
            },
        )
        bucket["operations_count"] += 1
        bucket["delta_total"] += signed_amount
        delta_total += signed_amount
        if signed_amount >= Decimal("0.00"):
            bucket["incoming_total"] += signed_amount
            incoming_total += signed_amount
        else:
            outgoing_amount = abs(signed_amount)
            bucket["outgoing_total"] += outgoing_amount
            outgoing_total += outgoing_amount

    summary = list(summary_map.values())
    for row in summary:
        row["incoming_total"] = _format_decimal_for_json(row["incoming_total"])
        row["outgoing_total"] = _format_decimal_for_json(row["outgoing_total"])
        row["delta_total"] = _format_decimal_for_json(row["delta_total"])
    summary.sort(key=lambda row: (row["label"],))
    return {
        "rows": summary,
        "incoming_total": incoming_total.quantize(Decimal("0.01")),
        "outgoing_total": outgoing_total.quantize(Decimal("0.01")),
        "delta_total": delta_total.quantize(Decimal("0.01")),
    }


def _build_payment_method_summary(paid_orders, refunded_orders):
    summary_map = {}

    for order in paid_orders:
        method = order.payment_method or ""
        bucket = summary_map.setdefault(
            method,
            {
                "payment_method": method,
                "label": order.get_payment_method_display() or "Не указан",
                "paid_orders_count": 0,
                "paid_total": Decimal("0.00"),
                "refunded_orders_count": 0,
                "refunded_total": Decimal("0.00"),
                "net_total": Decimal("0.00"),
                "affects_cash": method == CustomerOrder.PaymentMethod.CASH,
            },
        )
        bucket["paid_orders_count"] += 1
        bucket["paid_total"] += order.total_amount
        bucket["net_total"] += order.total_amount

    for order in refunded_orders:
        method = order.payment_method or ""
        bucket = summary_map.setdefault(
            method,
            {
                "payment_method": method,
                "label": order.get_payment_method_display() or "Не указан",
                "paid_orders_count": 0,
                "paid_total": Decimal("0.00"),
                "refunded_orders_count": 0,
                "refunded_total": Decimal("0.00"),
                "net_total": Decimal("0.00"),
                "affects_cash": method == CustomerOrder.PaymentMethod.CASH,
            },
        )
        bucket["refunded_orders_count"] += 1
        bucket["refunded_total"] += order.total_amount
        bucket["net_total"] -= order.total_amount

    summary = list(summary_map.values())
    for row in summary:
        row["paid_total"] = _format_decimal_for_json(row["paid_total"])
        row["refunded_total"] = _format_decimal_for_json(row["refunded_total"])
        row["net_total"] = _format_decimal_for_json(row["net_total"])
    summary.sort(key=lambda row: (not row["affects_cash"], row["label"]))
    return summary


def _build_payment_flow_summary(paid_orders, refunded_orders):
    paid_orders = list(paid_orders)
    refunded_orders = list(refunded_orders)

    cash_sales_total = sum(
        (
            order.total_amount
            for order in paid_orders
            if order.payment_method == CustomerOrder.PaymentMethod.CASH
        ),
        Decimal("0.00"),
    ).quantize(Decimal("0.01"))
    cashless_sales_total = sum(
        (
            order.total_amount
            for order in paid_orders
            if order.payment_method
            and order.payment_method != CustomerOrder.PaymentMethod.CASH
        ),
        Decimal("0.00"),
    ).quantize(Decimal("0.01"))
    refunds_total = sum((order.total_amount for order in refunded_orders), Decimal("0.00")).quantize(
        Decimal("0.01")
    )
    cash_refunds_total = sum(
        (
            order.total_amount
            for order in refunded_orders
            if order.payment_method == CustomerOrder.PaymentMethod.CASH
        ),
        Decimal("0.00"),
    ).quantize(Decimal("0.01"))
    net_cash_total = (cash_sales_total - cash_refunds_total).quantize(Decimal("0.01"))

    return {
        "payment_method_summary": _build_payment_method_summary(paid_orders, refunded_orders),
        "cash_sales_total": cash_sales_total,
        "cashless_sales_total": cashless_sales_total,
        "refunds_total": refunds_total,
        "cash_refunds_total": cash_refunds_total,
        "net_cash_total": net_cash_total,
    }


def _build_staff_order_summary(orders, *, user_attr, amount_attr):
    summary_map = {}

    for order in orders:
        user = getattr(order, user_attr, None)
        if user is None:
            continue

        bucket = summary_map.setdefault(
            user.pk,
            {
                "user_id": user.pk,
                "username": user.get_username(),
                "name": _staff_display_name(user),
                "role_label": get_role_label(user),
                "orders_count": 0,
                "paid_orders_count": 0,
                amount_attr: Decimal("0.00"),
            },
        )
        bucket["orders_count"] += 1
        if order.payment_status == CustomerOrder.PaymentStatus.PAID:
            bucket["paid_orders_count"] += 1
        bucket[amount_attr] += order.total_amount

    summary = list(summary_map.values())
    for row in summary:
        row[amount_attr] = _format_decimal_for_json(row[amount_attr])

    summary.sort(
        key=lambda row: (-row["orders_count"], -Decimal(row[amount_attr]), row["name"], row["username"])
    )
    return summary


def _replenishment_quantity(ingredient):
    shortage = ingredient.min_stock_level - ingredient.available_quantity
    return max(shortage, Decimal("0.00")).quantize(Decimal("0.01"))


def _resolve_procurement_supplier(request):
    raw_supplier_id = request.GET.get("supplier")
    if request.method == "POST":
        raw_supplier_id = request.POST.get("supplier_filter", raw_supplier_id)

    if not raw_supplier_id:
        return None

    try:
        supplier_id = int(raw_supplier_id)
    except (TypeError, ValueError):
        return None

    return Supplier.objects.filter(pk=supplier_id, is_active=True).first()


def _build_procurement_supplier_snapshots(ingredients):
    today = timezone.localdate()
    suppliers = list(
        Supplier.objects.filter(is_active=True)
        .annotate(
            pending_orders_count=Count(
                "purchase_orders",
                filter=Q(purchase_orders__status=PurchaseOrder.Status.PENDING),
                distinct=True,
            ),
            received_orders_count=Count(
                "purchase_orders",
                filter=Q(purchase_orders__status=PurchaseOrder.Status.RECEIVED),
                distinct=True,
            ),
            overdue_orders_count=Count(
                "purchase_orders",
                filter=Q(
                    purchase_orders__status=PurchaseOrder.Status.PENDING,
                    purchase_orders__expected_for__lt=today,
                ),
                distinct=True,
            ),
        )
        .order_by("name")
    )

    snapshots_by_supplier_id = {
        supplier.pk: {
            "supplier": supplier,
            "assigned_ingredients_count": 0,
            "low_stock_ingredients_count": 0,
            "replenishment_lines": [],
            "pending_orders_count": supplier.pending_orders_count,
            "received_orders_count": supplier.received_orders_count,
            "overdue_orders_count": supplier.overdue_orders_count,
        }
        for supplier in suppliers
    }
    unassigned_low_stock_ingredients = []

    for ingredient in ingredients:
        recommended_quantity = _replenishment_quantity(ingredient)
        if ingredient.preferred_supplier_id and ingredient.preferred_supplier_id in snapshots_by_supplier_id:
            snapshot = snapshots_by_supplier_id[ingredient.preferred_supplier_id]
            snapshot["assigned_ingredients_count"] += 1
            if recommended_quantity > Decimal("0.00"):
                snapshot["low_stock_ingredients_count"] += 1
                snapshot["replenishment_lines"].append(
                    {
                        "ingredient": ingredient,
                        "recommended_quantity": recommended_quantity,
                    }
                )
        elif recommended_quantity > Decimal("0.00"):
            unassigned_low_stock_ingredients.append(
                {
                    "ingredient": ingredient,
                    "recommended_quantity": recommended_quantity,
                }
            )

    snapshots = list(snapshots_by_supplier_id.values())
    for snapshot in snapshots:
        snapshot["replenishment_lines"].sort(
            key=lambda row: (-row["recommended_quantity"], row["ingredient"].name)
        )
        snapshot["priority_lines"] = snapshot["replenishment_lines"][:3]
        snapshot["needs_attention"] = bool(snapshot["replenishment_lines"])

    snapshots.sort(
        key=lambda snapshot: (
            -snapshot["low_stock_ingredients_count"],
            -snapshot["pending_orders_count"],
            snapshot["supplier"].name,
        )
    )
    unassigned_low_stock_ingredients.sort(
        key=lambda row: (-row["recommended_quantity"], row["ingredient"].name)
    )
    return snapshots, unassigned_low_stock_ingredients


def _resolve_report_period(request):
    form = ReportFilterForm(request.GET or None)
    default_date_from = form.fields["date_from"].initial
    default_date_to = form.fields["date_to"].initial

    if form.is_bound and form.is_valid():
        return (
            form,
            form.cleaned_data["date_from"],
            form.cleaned_data["date_to"],
            form.cleaned_data.get("source", ""),
            form.cleaned_data.get("payment_method", ""),
            form.cleaned_data.get("payment_scope", ""),
        )

    return form, default_date_from, default_date_to, "", "", ""


def _build_report_filter_summary(source, payment_method, payment_scope):
    summary = []
    if source:
        summary.append({"label": "Источник", "value": CustomerOrder.Source(source).label})
    if payment_method:
        summary.append({"label": "Оплата", "value": CustomerOrder.PaymentMethod(payment_method).label})
    if payment_scope == "paid":
        summary.append({"label": "Контур", "value": "Только оплаты"})
    elif payment_scope == "refunded":
        summary.append({"label": "Контур", "value": "Только возвраты"})
    return summary


def _build_report_presets(date_from, date_to, *, source, payment_method, payment_scope):
    preset_definitions = [
        {
            "key": "all",
            "label": "Весь контур",
            "description": "Все заказы, оплаты и возвраты за выбранный период.",
            "source": "",
            "payment_method": "",
            "payment_scope": "",
        },
        {
            "key": "backoffice_cash",
            "label": "Касса backoffice",
            "description": "Наличные заказы внутреннего контура и их влияние на кассу.",
            "source": CustomerOrder.Source.BACKOFFICE,
            "payment_method": CustomerOrder.PaymentMethod.CASH,
            "payment_scope": "",
        },
        {
            "key": "online_storefront",
            "label": "Онлайн-витрина",
            "description": "Публичные онлайн-заказы без смешения с внутренней стойкой.",
            "source": CustomerOrder.Source.WEBSITE,
            "payment_method": CustomerOrder.PaymentMethod.ONLINE,
            "payment_scope": "",
        },
        {
            "key": "refunds",
            "label": "Все возвраты",
            "description": "Возвраты по всем каналам и способам оплаты.",
            "source": "",
            "payment_method": "",
            "payment_scope": "refunded",
        },
    ]

    presets = []
    for preset in preset_definitions:
        preset_params = {
            "date_from": date_from.isoformat(),
            "date_to": date_to.isoformat(),
            "source": preset["source"],
            "payment_method": preset["payment_method"],
            "payment_scope": preset["payment_scope"],
        }
        presets.append(
            {
                **preset,
                "params": preset_params,
                "is_active": (
                    preset["source"] == source
                    and preset["payment_method"] == payment_method
                    and preset["payment_scope"] == payment_scope
                ),
            }
        )
    return presets


def _available_shift_close_stocktakes(shift_session, closed_at):
    queryset = StocktakeSession.objects.filter(
        is_shift_close=True,
        shift_closure__isnull=True,
    ).order_by("-applied_at", "-id")
    if shift_session and closed_at:
        queryset = queryset.filter(
            applied_at__gte=shift_session.started_at,
            applied_at__lte=closed_at,
        )
    return queryset


def _build_shift_open_summary(active_shifts):
    active_shifts = list(active_shifts)
    if not active_shifts:
        return {
            "active_count": 0,
            "team_members_count": 0,
            "opening_cash_total": Decimal("0.00"),
            "cash_operations_total": Decimal("0.00"),
            "started_at": None,
        }

    unique_staff_ids = set()
    opening_cash_total = Decimal("0.00")
    cash_operations_total = Decimal("0.00")
    started_at = min(shift.started_at for shift in active_shifts)
    for shift in active_shifts:
        opening_cash_total += shift.opening_cash_amount
        unique_staff_ids.update(shift.assigned_staff.values_list("id", flat=True))
        cash_operations_total += sum(
            (
                operation.amount * _cash_operation_sign(operation.operation_type)
                for operation in shift.cash_operations.all()
            ),
            Decimal("0.00"),
        )

    return {
        "active_count": len(active_shifts),
        "team_members_count": len(unique_staff_ids),
        "opening_cash_total": opening_cash_total.quantize(Decimal("0.01")),
        "cash_operations_total": cash_operations_total.quantize(Decimal("0.01")),
        "started_at": started_at,
    }


def _build_shift_close_snapshot(shift_session, closed_at, stocktake_session=None, actual_cash_amount=None):
    started_at = shift_session.started_at
    orders = list(
        CustomerOrder.objects.filter(created_at__gte=started_at, created_at__lte=closed_at)
        .select_related("created_by__employee_profile", "kitchen_actor__employee_profile")
        .order_by("created_at", "id")
    )
    order_ids = [order.pk for order in orders]
    paid_orders = CustomerOrder.objects.filter(
        payment_status=CustomerOrder.PaymentStatus.PAID,
        paid_at__gte=started_at,
        paid_at__lte=closed_at,
    )
    refunded_orders = CustomerOrder.objects.filter(
        payment_status=CustomerOrder.PaymentStatus.REFUNDED,
        refunded_at__gte=started_at,
        refunded_at__lte=closed_at,
    )
    pending_orders_count = sum(
        1
        for order in orders
        if order.payment_status == CustomerOrder.PaymentStatus.PENDING
        and order.status != CustomerOrder.Status.CANCELLED
    )
    refunded_orders_count = refunded_orders.count()
    revenue_total = paid_orders.aggregate(total=Sum("total_amount"))["total"] or Decimal("0.00")
    paid_orders_count = paid_orders.count()
    average_check = (
        (revenue_total / paid_orders_count).quantize(Decimal("0.01"))
        if paid_orders_count
        else Decimal("0.00")
    )
    writeoff_movements = StockMovement.objects.filter(
        created_at__gte=started_at,
        created_at__lte=closed_at,
        movement_type__in=[
            StockMovement.MovementType.SPOILAGE,
            StockMovement.MovementType.EXPIRY,
            StockMovement.MovementType.ADJUSTMENT,
            StockMovement.MovementType.STOCKTAKE_SHORTAGE,
        ],
    )
    top_menu_items = list(
        CustomerOrderItem.objects.filter(order_id__in=order_ids)
        .values("menu_item_name")
        .annotate(
            total_quantity=Sum("quantity"),
            total_revenue=Sum("line_total"),
        )
        .order_by("-total_quantity", "-total_revenue", "menu_item_name")[:5]
    )
    for item in top_menu_items:
        item["total_revenue"] = _format_decimal_for_json(item["total_revenue"] or Decimal("0.00"))
    source_summary = list(
        CustomerOrder.objects.filter(pk__in=order_ids)
        .values("source")
        .annotate(
            orders_count=Count("id"),
            paid_count=Count("id", filter=Q(payment_status=CustomerOrder.PaymentStatus.PAID)),
        )
        .order_by("source")
    )
    for item in source_summary:
        item["label"] = CustomerOrder.Source(item["source"]).label

    payment_summary = list(
        CustomerOrder.objects.filter(pk__in=order_ids)
        .exclude(
            status=CustomerOrder.Status.CANCELLED,
            payment_status=CustomerOrder.PaymentStatus.PENDING,
        )
        .values("payment_status")
        .annotate(
            orders_count=Count("id"),
            total_amount=Sum("total_amount"),
        )
        .order_by("payment_status")
    )
    for item in payment_summary:
        item["label"] = CustomerOrder.PaymentStatus(item["payment_status"]).label
        item["total_amount"] = _format_decimal_for_json(item["total_amount"] or Decimal("0.00"))

    payment_flow_summary = _build_payment_flow_summary(list(paid_orders), list(refunded_orders))
    cash_operations = list(
        shift_session.cash_operations.filter(
            created_at__gte=started_at,
            created_at__lte=closed_at,
        )
    )
    cash_operation_summary = _build_cash_operation_summary(cash_operations)

    stocktake_discrepancy_lines_count = 0
    if stocktake_session is not None:
        stocktake_discrepancy_lines_count = sum(
            1 for line in stocktake_session.lines.all() if line.difference_quantity != Decimal("0.00")
        )

    assigned_staff_summary = _build_assigned_staff_summary(shift_session.assigned_staff.all())
    expected_cash_amount = (
        shift_session.opening_cash_amount
        + payment_flow_summary["cash_sales_total"]
        - payment_flow_summary["cash_refunds_total"]
        + cash_operation_summary["delta_total"]
    ).quantize(Decimal("0.01"))
    actual_cash_amount = (
        Decimal(actual_cash_amount).quantize(Decimal("0.01"))
        if actual_cash_amount is not None
        else expected_cash_amount
    )
    cash_variance_amount = (actual_cash_amount - expected_cash_amount).quantize(Decimal("0.01"))

    summary = {
        "orders_count": len(orders),
        "paid_orders_count": paid_orders_count,
        "pending_payment_orders_count": pending_orders_count,
        "refunded_orders_count": refunded_orders_count,
        "completed_orders_count": sum(1 for order in orders if order.status == CustomerOrder.Status.COMPLETED),
        "cancelled_orders_count": sum(1 for order in orders if order.status == CustomerOrder.Status.CANCELLED),
        "revenue_total": revenue_total.quantize(Decimal("0.01")),
        "average_check": average_check,
        "writeoff_events_count": writeoff_movements.count(),
        "stocktake_discrepancy_lines_count": stocktake_discrepancy_lines_count,
        "opening_cash_amount": shift_session.opening_cash_amount.quantize(Decimal("0.01")),
        "cash_sales_total": payment_flow_summary["cash_sales_total"],
        "cashless_sales_total": payment_flow_summary["cashless_sales_total"],
        "cash_refunds_total": payment_flow_summary["cash_refunds_total"],
        "cash_operations_total": cash_operation_summary["delta_total"],
        "cash_operations_incoming_total": cash_operation_summary["incoming_total"],
        "cash_operations_outgoing_total": cash_operation_summary["outgoing_total"],
        "expected_cash_amount": expected_cash_amount,
        "actual_cash_amount": actual_cash_amount,
        "cash_variance_amount": cash_variance_amount,
    }

    return {
        "shift_session": shift_session,
        "summary": summary,
        "top_menu_items": top_menu_items,
        "source_summary": source_summary,
        "payment_summary": payment_summary,
        "payment_method_summary": payment_flow_summary["payment_method_summary"],
        "cash_operation_summary": cash_operation_summary["rows"],
        "assigned_staff_summary": assigned_staff_summary,
        "desk_staff_summary": _build_staff_order_summary(
            orders,
            user_attr="created_by",
            amount_attr="revenue_total",
        ),
        "kitchen_staff_summary": _build_staff_order_summary(
            [order for order in orders if order.kitchen_actor_id],
            user_attr="kitchen_actor",
            amount_attr="handled_total",
        ),
    }


def _build_active_shift_analytics(active_shifts, *, as_of=None):
    active_shifts = list(active_shifts)
    resolved_as_of = timezone.localtime(as_of or timezone.now())
    if not active_shifts:
        return {
            "shift_session": None,
            "as_of": resolved_as_of,
            "summary": None,
            "payment_method_summary": [],
            "cash_operation_summary": [],
            "recent_cash_operations": [],
            "has_multiple_active_shifts": False,
            "other_active_shifts_count": 0,
        }

    primary_shift = min(active_shifts, key=lambda shift: (shift.started_at, shift.pk))
    snapshot = _build_shift_close_snapshot(primary_shift, resolved_as_of)
    return {
        "shift_session": primary_shift,
        "as_of": resolved_as_of,
        "summary": snapshot["summary"],
        "payment_method_summary": snapshot["payment_method_summary"],
        "cash_operation_summary": snapshot["cash_operation_summary"],
        "recent_cash_operations": _recent_cash_operations(limit=6, shift_session=primary_shift),
        "has_multiple_active_shifts": len(active_shifts) > 1,
        "other_active_shifts_count": max(len(active_shifts) - 1, 0),
    }


def _empty_payment_period_row():
    return {
        "paid_orders_count": 0,
        "refunded_orders_count": 0,
        "revenue_total": Decimal("0.00"),
        "refunds_total": Decimal("0.00"),
        "cash_sales_total": Decimal("0.00"),
        "cashless_sales_total": Decimal("0.00"),
        "cash_refunds_total": Decimal("0.00"),
        "net_cash_total": Decimal("0.00"),
    }


def _build_payment_period_rows(date_from, date_to, paid_orders, refunded_orders, *, period):
    rows_by_key = {}

    def bucket_for(key):
        return rows_by_key.setdefault(key, _empty_payment_period_row())

    for order in paid_orders:
        paid_day = timezone.localtime(order.paid_at).date()
        if period == "week":
            key = paid_day - timedelta(days=paid_day.weekday())
        else:
            key = paid_day
        bucket = bucket_for(key)
        bucket["paid_orders_count"] += 1
        bucket["revenue_total"] += order.total_amount
        if order.payment_method == CustomerOrder.PaymentMethod.CASH:
            bucket["cash_sales_total"] += order.total_amount
        else:
            bucket["cashless_sales_total"] += order.total_amount

    for order in refunded_orders:
        refunded_day = timezone.localtime(order.refunded_at).date()
        if period == "week":
            key = refunded_day - timedelta(days=refunded_day.weekday())
        else:
            key = refunded_day
        bucket = bucket_for(key)
        bucket["refunded_orders_count"] += 1
        bucket["refunds_total"] += order.total_amount
        if order.payment_method == CustomerOrder.PaymentMethod.CASH:
            bucket["cash_refunds_total"] += order.total_amount

    rows = []
    for key in sorted(rows_by_key.keys()):
        row = rows_by_key[key]
        row["revenue_total"] = row["revenue_total"].quantize(Decimal("0.01"))
        row["refunds_total"] = row["refunds_total"].quantize(Decimal("0.01"))
        row["cash_sales_total"] = row["cash_sales_total"].quantize(Decimal("0.01"))
        row["cashless_sales_total"] = row["cashless_sales_total"].quantize(Decimal("0.01"))
        row["cash_refunds_total"] = row["cash_refunds_total"].quantize(Decimal("0.01"))
        row["net_cash_total"] = (row["cash_sales_total"] - row["cash_refunds_total"]).quantize(
            Decimal("0.01")
        )
        if period == "week":
            row["week_start"] = max(key, date_from)
            row["week_end"] = min(key + timedelta(days=6), date_to)
        else:
            row["day"] = key
        rows.append(row)
    return rows


@transaction.atomic
def _open_shift_session(*, started_at, opening_cash_amount, assigned_staff, comment, actor):
    if _active_shift_sessions().exists():
        raise ValidationError("Сначала закройте текущую открытую смену.")

    assigned_staff = list(assigned_staff)
    if actor.is_authenticated and all(user.pk != actor.pk for user in assigned_staff):
        assigned_staff.append(actor)

    shift_session = ShiftSession.objects.create(
        opened_by=actor if actor.is_authenticated else None,
        opened_by_name=_staff_display_name(actor if actor.is_authenticated else None),
        opened_by_role=get_role_label(actor),
        started_at=started_at,
        opening_cash_amount=Decimal(opening_cash_amount).quantize(Decimal("0.01")),
        comment=comment,
        assigned_staff_summary=_build_assigned_staff_summary(assigned_staff),
    )
    shift_session.assigned_staff.set(assigned_staff)
    log_action(
        ActionLog.ActionType.SHIFT_OPENED,
        (
            f"Открыта смена {shift_session.number} с остатком кассы "
            f"{shift_session.opening_cash_amount} ₽."
        ),
        actor=actor,
        target=shift_session,
        metadata={
            "shift_session_id": shift_session.pk,
            "assigned_staff_count": len(assigned_staff),
            "opening_cash_amount": str(shift_session.opening_cash_amount),
        },
    )
    return shift_session


@transaction.atomic
def _create_shift_cash_operation(*, shift_session, operation_type, amount, note, actor):
    operation = ShiftCashOperation.objects.create(
        shift_session=shift_session,
        operation_type=operation_type,
        amount=Decimal(amount).quantize(Decimal("0.01")),
        note=note,
        created_by=actor if actor.is_authenticated else None,
    )
    signed_amount = (operation.amount * _cash_operation_sign(operation.operation_type)).quantize(Decimal("0.01"))
    log_action(
        ActionLog.ActionType.CASH_OPERATION_CREATED,
        (
            f"По смене {shift_session.number} проведена операция "
            f"'{operation.get_operation_type_display()}' на сумму {operation.amount} ₽."
        ),
        actor=actor,
        target=operation,
        metadata={
            "shift_session_id": shift_session.pk,
            "cash_operation_id": operation.pk,
            "operation_type": operation.operation_type,
            "amount": str(operation.amount),
            "signed_amount": str(signed_amount),
        },
    )
    return operation


@transaction.atomic
def _create_shift_closure(*, shift_session, closed_at, stocktake_session, actual_cash_amount, comment, actor):
    snapshot = _build_shift_close_snapshot(
        shift_session,
        closed_at,
        stocktake_session=stocktake_session,
        actual_cash_amount=actual_cash_amount,
    )
    top_menu_item = snapshot["top_menu_items"][0] if snapshot["top_menu_items"] else None
    closure = ShiftClosure.objects.create(
        shift_session=shift_session,
        opened_by=shift_session.opened_by,
        closed_by=actor if actor.is_authenticated else None,
        opened_by_name=shift_session.opened_by_name,
        opened_by_role=shift_session.opened_by_role,
        closed_by_name=_staff_display_name(actor if actor.is_authenticated else None),
        closed_by_role=get_role_label(actor),
        started_at=shift_session.started_at,
        closed_at=closed_at,
        stocktake_session=stocktake_session,
        comment=comment,
        opening_cash_amount=snapshot["summary"]["opening_cash_amount"],
        cash_sales_total=snapshot["summary"]["cash_sales_total"],
        cashless_sales_total=snapshot["summary"]["cashless_sales_total"],
        cash_refunds_total=snapshot["summary"]["cash_refunds_total"],
        cash_operations_total=snapshot["summary"]["cash_operations_total"],
        expected_cash_amount=snapshot["summary"]["expected_cash_amount"],
        actual_cash_amount=snapshot["summary"]["actual_cash_amount"],
        cash_variance_amount=snapshot["summary"]["cash_variance_amount"],
        orders_count=snapshot["summary"]["orders_count"],
        paid_orders_count=snapshot["summary"]["paid_orders_count"],
        pending_payment_orders_count=snapshot["summary"]["pending_payment_orders_count"],
        refunded_orders_count=snapshot["summary"]["refunded_orders_count"],
        completed_orders_count=snapshot["summary"]["completed_orders_count"],
        cancelled_orders_count=snapshot["summary"]["cancelled_orders_count"],
        revenue_total=snapshot["summary"]["revenue_total"],
        average_check=snapshot["summary"]["average_check"],
        writeoff_events_count=snapshot["summary"]["writeoff_events_count"],
        stocktake_discrepancy_lines_count=snapshot["summary"]["stocktake_discrepancy_lines_count"],
        top_menu_item_name=top_menu_item["menu_item_name"] if top_menu_item else "",
        top_menu_item_quantity=top_menu_item["total_quantity"] if top_menu_item else 0,
        source_summary=snapshot["source_summary"],
        payment_summary=snapshot["payment_summary"],
        payment_method_summary=snapshot["payment_method_summary"],
        cash_operation_summary=snapshot["cash_operation_summary"],
        assigned_staff_summary=snapshot["assigned_staff_summary"],
        desk_staff_summary=snapshot["desk_staff_summary"],
        kitchen_staff_summary=snapshot["kitchen_staff_summary"],
    )
    shift_session.status = ShiftSession.Status.CLOSED
    shift_session.closed_at = closed_at
    shift_session.save(update_fields=["status", "closed_at"])
    log_action(
        ActionLog.ActionType.SHIFT_CLOSED,
        (
            f"Закрыта смена {closure.number} за период "
            f"{timezone.localtime(shift_session.started_at).strftime('%d.%m.%Y %H:%M')} - "
            f"{timezone.localtime(closed_at).strftime('%d.%m.%Y %H:%M')}."
        ),
        actor=actor,
        target=closure,
        metadata={
            "shift_closure_id": closure.pk,
            "shift_session_id": shift_session.pk,
            "stocktake_session_id": stocktake_session.pk if stocktake_session else None,
            "opened_by_id": shift_session.opened_by.pk if shift_session.opened_by else None,
            "closed_by_id": actor.pk if actor.is_authenticated else None,
            "orders_count": closure.orders_count,
            "revenue_total": str(closure.revenue_total),
            "cash_variance_amount": str(closure.cash_variance_amount),
        },
    )
    return closure


def _build_stocktake_reports(date_from, date_to):
    sessions = list(
        StocktakeSession.objects.select_related("created_by")
        .prefetch_related("lines__ingredient")
        .filter(applied_at__date__range=(date_from, date_to))
        .order_by("-applied_at", "-id")
    )

    sessions_count = len(sessions)
    shift_close_sessions_count = sum(1 for session in sessions if session.is_shift_close)
    discrepancy_lines = []
    reasons_map = {}
    ingredients_map = {}
    shortage_lines_count = 0
    surplus_lines_count = 0
    discrepancy_rows = []

    for session in sessions:
        for line in session.lines.all():
            difference_quantity = line.difference_quantity
            if difference_quantity == Decimal("0.00"):
                continue

            discrepancy_lines.append(line)
            discrepancy_rows.append(
                {
                    "session_number": session.number,
                    "applied_at": session.applied_at,
                    "created_by": session.created_by.get_username() if session.created_by else "",
                    "is_shift_close": session.is_shift_close,
                    "ingredient_name": line.ingredient.name,
                    "expected_quantity": line.expected_quantity,
                    "actual_quantity": line.actual_quantity,
                    "difference_quantity": difference_quantity,
                    "unit_label": line.ingredient.get_unit_display(),
                    "reason_label": line.get_discrepancy_reason_display(),
                    "note": line.note,
                }
            )
            reason_key = (line.discrepancy_reason, line.ingredient.unit)
            reason_bucket = reasons_map.setdefault(
                reason_key,
                {
                    "label": line.get_discrepancy_reason_display(),
                    "unit_label": line.ingredient.get_unit_display(),
                    "lines_count": 0,
                    "shortage_total": Decimal("0.00"),
                    "surplus_total": Decimal("0.00"),
                },
            )
            ingredient_key = (line.ingredient.name, line.ingredient.unit)
            ingredient_bucket = ingredients_map.setdefault(
                ingredient_key,
                {
                    "ingredient_name": line.ingredient.name,
                    "unit_label": line.ingredient.get_unit_display(),
                    "shortage_total": Decimal("0.00"),
                    "surplus_total": Decimal("0.00"),
                    "lines_count": 0,
                },
            )

            reason_bucket["lines_count"] += 1
            ingredient_bucket["lines_count"] += 1
            if difference_quantity < Decimal("0.00"):
                shortage_amount = abs(difference_quantity)
                shortage_lines_count += 1
                reason_bucket["shortage_total"] += shortage_amount
                ingredient_bucket["shortage_total"] += shortage_amount
            else:
                surplus_lines_count += 1
                reason_bucket["surplus_total"] += difference_quantity
                ingredient_bucket["surplus_total"] += difference_quantity

    reasons_summary = sorted(
        reasons_map.values(),
        key=lambda item: (
            -(item["shortage_total"] + item["surplus_total"]),
            -item["lines_count"],
            item["label"],
        ),
    )
    top_discrepancy_ingredients = sorted(
        ingredients_map.values(),
        key=lambda item: (
            -(item["shortage_total"] + item["surplus_total"]),
            -item["lines_count"],
            item["ingredient_name"],
        ),
    )[:8]

    return {
        "summary": {
            "sessions_count": sessions_count,
            "shift_close_sessions_count": shift_close_sessions_count,
            "discrepancy_lines_count": len(discrepancy_lines),
            "shortage_lines_count": shortage_lines_count,
            "surplus_lines_count": surplus_lines_count,
        },
        "reasons_summary": reasons_summary,
        "top_discrepancy_ingredients": top_discrepancy_ingredients,
        "sessions": sessions,
        "discrepancy_rows": discrepancy_rows,
    }


def _build_reports(date_from, date_to, *, source="", payment_method="", payment_scope=""):
    order_scope_filter = {}
    movement_order_scope_filter = {}
    if source:
        order_scope_filter["source"] = source
        movement_order_scope_filter["order__source"] = source
    if payment_method:
        order_scope_filter["payment_method"] = payment_method
        movement_order_scope_filter["order__payment_method"] = payment_method

    period_filter = {
        "created_at__date__range": (date_from, date_to),
        **order_scope_filter,
    }
    paid_filter = {
        "paid_at__date__range": (date_from, date_to),
        **order_scope_filter,
    }
    refunded_filter = {
        "refunded_at__date__range": (date_from, date_to),
        **order_scope_filter,
    }
    movement_filter = {"created_at__date__range": (date_from, date_to)}
    if payment_scope == "paid":
        orders_in_period = CustomerOrder.objects.filter(
            payment_status=CustomerOrder.PaymentStatus.PAID,
            **paid_filter,
        )
        paid_orders = orders_in_period
        refunded_orders = CustomerOrder.objects.none()
    elif payment_scope == "refunded":
        orders_in_period = CustomerOrder.objects.filter(
            payment_status=CustomerOrder.PaymentStatus.REFUNDED,
            **refunded_filter,
        )
        paid_orders = CustomerOrder.objects.none()
        refunded_orders = orders_in_period
    else:
        orders_in_period = CustomerOrder.objects.filter(**period_filter)
        paid_orders = CustomerOrder.objects.filter(payment_status=CustomerOrder.PaymentStatus.PAID, **paid_filter)
        refunded_orders = CustomerOrder.objects.filter(
            payment_status=CustomerOrder.PaymentStatus.REFUNDED,
            **refunded_filter,
        )

    order_ids_in_period = list(orders_in_period.values_list("id", flat=True))
    production_filter = {
        "movement_type": StockMovement.MovementType.PRODUCTION,
        **movement_filter,
        **movement_order_scope_filter,
    }
    if payment_scope:
        production_filter["order_id__in"] = order_ids_in_period
    paid_orders_list = list(paid_orders)
    refunded_orders_list = list(refunded_orders)
    payment_flow_summary = _build_payment_flow_summary(paid_orders_list, refunded_orders_list)

    revenue_total = sum((order.total_amount for order in paid_orders_list), Decimal("0.00")).quantize(
        Decimal("0.01")
    )
    paid_orders_count = len(paid_orders_list)
    average_check = (
        (revenue_total / paid_orders_count).quantize(Decimal("0.01"))
        if paid_orders_count
        else Decimal("0.00")
    )

    top_menu_items = list(
        CustomerOrderItem.objects.filter(
            order_id__in=order_ids_in_period,
        )
        .values("menu_item_name")
        .annotate(
            total_quantity=Sum("quantity"),
            total_revenue=Sum("line_total"),
            orders_count=Count("order", distinct=True),
        )
        .order_by("-total_revenue", "-total_quantity", "menu_item_name")[:6]
    )

    writeoffs_by_reason = list(
        StockMovement.objects.filter(
            movement_type__in=[
                StockMovement.MovementType.SPOILAGE,
                StockMovement.MovementType.EXPIRY,
                StockMovement.MovementType.ADJUSTMENT,
            ],
            **movement_filter,
        )
        .values("movement_type", "ingredient__unit")
        .annotate(
            total_quantity=Sum("quantity"),
            ingredients_count=Count("ingredient", distinct=True),
        )
        .order_by("movement_type", "ingredient__unit")
    )
    for item in writeoffs_by_reason:
        item["label"] = StockMovement.MovementType(item["movement_type"]).label
        item["unit_label"] = Ingredient.Unit(item["ingredient__unit"]).label

    top_ingredients = list(
        StockMovement.objects.filter(**production_filter)
        .values("ingredient__name", "ingredient__unit")
        .annotate(
            total_quantity=Sum("quantity"),
            related_orders=Count("order", distinct=True),
        )
        .order_by("-total_quantity", "ingredient__name")[:8]
    )
    for item in top_ingredients:
        item["unit_label"] = Ingredient.Unit(item["ingredient__unit"]).label

    revenue_by_day = _build_payment_period_rows(
        date_from,
        date_to,
        paid_orders_list,
        refunded_orders_list,
        period="day",
    )
    revenue_by_week = _build_payment_period_rows(
        date_from,
        date_to,
        paid_orders_list,
        refunded_orders_list,
        period="week",
    )

    source_summary = list(
        orders_in_period.values("source")
        .annotate(
            orders_count=Count("id"),
            paid_count=Count("id", filter=Q(payment_status=CustomerOrder.PaymentStatus.PAID)),
        )
        .order_by("source")
    )
    for item in source_summary:
        item["label"] = CustomerOrder.Source(item["source"]).label

    summary = {
        "orders_count": orders_in_period.count(),
        "paid_orders_count": paid_orders_count,
        "refunded_orders_count": len(refunded_orders_list),
        "completed_orders_count": orders_in_period.filter(status=CustomerOrder.Status.COMPLETED).count(),
        "pending_orders_count": orders_in_period.exclude(
            status__in=[CustomerOrder.Status.COMPLETED, CustomerOrder.Status.CANCELLED]
        ).count(),
        "revenue_total": revenue_total,
        "average_check": average_check,
        "cash_sales_total": payment_flow_summary["cash_sales_total"],
        "cashless_sales_total": payment_flow_summary["cashless_sales_total"],
        "refunds_total": payment_flow_summary["refunds_total"],
        "cash_refunds_total": payment_flow_summary["cash_refunds_total"],
        "net_cash_total": payment_flow_summary["net_cash_total"],
        "writeoff_events_count": StockMovement.objects.filter(
            movement_type__in=[
                StockMovement.MovementType.SPOILAGE,
                StockMovement.MovementType.EXPIRY,
                StockMovement.MovementType.ADJUSTMENT,
            ],
            **movement_filter,
        ).count(),
        "production_movements_count": StockMovement.objects.filter(**production_filter).count(),
    }

    return {
        "summary": summary,
        "top_menu_items": top_menu_items,
        "writeoffs_by_reason": writeoffs_by_reason,
        "top_ingredients": top_ingredients,
        "revenue_by_day": revenue_by_day,
        "revenue_by_week": revenue_by_week,
        "source_summary": source_summary,
        "payment_method_summary": payment_flow_summary["payment_method_summary"],
    }


def _yes_no(value):
    return "Да" if value else "Нет"


def _build_report_export_sections(date_from, date_to, report_data, report_filter_summary):
    summary = report_data["summary"]
    filter_label = (
        ", ".join(f"{item['label']}: {item['value']}" for item in report_filter_summary)
        if report_filter_summary
        else "Без дополнительных фильтров"
    )
    return [
        {
            "title": "Сводка",
            "headers": ["Показатель", "Значение"],
            "rows": [
                ["Период", f"{date_from.isoformat()} - {date_to.isoformat()}"],
                ["Фильтры", filter_label],
                ["Заказы", summary["orders_count"]],
                ["Оплаченные заказы", summary["paid_orders_count"]],
                ["Возвраты", summary["refunded_orders_count"]],
                ["Выручка", summary["revenue_total"]],
                ["Наличные продажи", summary["cash_sales_total"]],
                ["Безналичные продажи", summary["cashless_sales_total"]],
                ["Сумма возвратов", summary["refunds_total"]],
                ["Возвраты наличными", summary["cash_refunds_total"]],
                ["Чистый cash-flow", summary["net_cash_total"]],
                ["Средний чек", summary["average_check"]],
            ],
        },
        {
            "title": "Способы оплаты",
            "headers": [
                "Способ",
                "Влияет на кассу",
                "Оплаченных заказов",
                "Оплачено",
                "Возвратов",
                "Возвращено",
                "Итого",
            ],
            "rows": [
                [
                    item["label"],
                    "Да" if item["affects_cash"] else "Нет",
                    item["paid_orders_count"],
                    item["paid_total"],
                    item["refunded_orders_count"],
                    item["refunded_total"],
                    item["net_total"],
                ]
                for item in report_data["payment_method_summary"]
            ],
        },
        {
            "title": "Источники заказов",
            "headers": ["Источник", "Заказов", "Оплачено"],
            "rows": [
                [item["label"], item["orders_count"], item["paid_count"]]
                for item in report_data["source_summary"]
            ],
        },
        {
            "title": "Топ меню",
            "headers": ["Позиция", "Количество", "Выручка", "Заказов"],
            "rows": [
                [
                    item["menu_item_name"],
                    item["total_quantity"],
                    item["total_revenue"],
                    item["orders_count"],
                ]
                for item in report_data["top_menu_items"]
            ],
        },
        {
            "title": "Дни",
            "headers": [
                "День",
                "Оплачено",
                "Возвраты",
                "Выручка",
                "Сумма возвратов",
                "Наличные",
                "Безнал",
                "Возвраты наличными",
                "Cash-flow",
            ],
            "rows": [
                [
                    item["day"].isoformat(),
                    item["paid_orders_count"],
                    item["refunded_orders_count"],
                    item["revenue_total"],
                    item["refunds_total"],
                    item["cash_sales_total"],
                    item["cashless_sales_total"],
                    item["cash_refunds_total"],
                    item["net_cash_total"],
                ]
                for item in report_data["revenue_by_day"]
            ],
        },
        {
            "title": "Недели",
            "headers": [
                "Начало недели",
                "Конец недели",
                "Оплачено",
                "Возвраты",
                "Выручка",
                "Сумма возвратов",
                "Наличные",
                "Безнал",
                "Возвраты наличными",
                "Cash-flow",
            ],
            "rows": [
                [
                    item["week_start"].isoformat(),
                    item["week_end"].isoformat(),
                    item["paid_orders_count"],
                    item["refunded_orders_count"],
                    item["revenue_total"],
                    item["refunds_total"],
                    item["cash_sales_total"],
                    item["cashless_sales_total"],
                    item["cash_refunds_total"],
                    item["net_cash_total"],
                ]
                for item in report_data["revenue_by_week"]
            ],
        },
        {
            "title": "Списания",
            "headers": ["Причина", "Количество", "Единица", "Ингредиентов"],
            "rows": [
                [
                    item["label"],
                    item["total_quantity"],
                    item["unit_label"],
                    item["ingredients_count"],
                ]
                for item in report_data["writeoffs_by_reason"]
            ],
        },
        {
            "title": "Ингредиенты",
            "headers": ["Ингредиент", "Количество", "Единица", "Заказов"],
            "rows": [
                [
                    item["ingredient__name"],
                    item["total_quantity"],
                    item["unit_label"],
                    item["related_orders"],
                ]
                for item in report_data["top_ingredients"]
            ],
        },
    ]


def _build_report_export_filename(date_from, date_to, *, source, payment_method, payment_scope, extension):
    parts = ["freshbalance-report", date_from.isoformat(), date_to.isoformat()]
    if source:
        parts.append(source)
    if payment_method:
        parts.append(payment_method)
    if payment_scope:
        parts.append(payment_scope)
    return f"{'-'.join(parts)}.{extension}"


def _build_snapshot_export_filename(prefix, extension):
    return f"freshbalance-{prefix}-{timezone.localdate().isoformat()}.{extension}"


def _build_period_export_filename(prefix, date_from, date_to, extension):
    return f"freshbalance-{prefix}-{date_from.isoformat()}-{date_to.isoformat()}.{extension}"


def _build_export_url(request, export_format):
    query = request.GET.copy()
    query["export"] = export_format
    return f"?{query.urlencode()}"


def _build_live_url(route_name, params=None):
    params = {key: value for key, value in (params or {}).items() if value not in (None, "")}
    url = reverse(route_name)
    if not params:
        return url
    return f"{url}?{urlencode(params)}"


def _format_local_datetime(value, *, pattern="%Y-%m-%d %H:%M"):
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


def _payment_ui_context():
    payment_form = BackofficeOrderPaymentForm()
    return {
        "payment_method_choices": payment_form.fields["payment_method"].choices,
    }


def _decorate_payment_operations(payments):
    for payment in payments:
        payment.provider_label = _payment_provider_label(payment.provider_code)
    return payments


def _attach_order_payment_state(order):
    payments = _decorate_payment_operations(list(order.payments.all()))
    successful_operations = [payment for payment in payments if payment.is_successful]
    successful_charges = [payment for payment in successful_operations if payment.is_charge]
    successful_refunds = [payment for payment in successful_operations if payment.is_refund]
    successful_charges_total = sum((payment.amount for payment in successful_charges), Decimal("0.00")).quantize(
        Decimal("0.01")
    )
    successful_refunds_total = sum((payment.amount for payment in successful_refunds), Decimal("0.00")).quantize(
        Decimal("0.01")
    )
    net_paid_total = (successful_charges_total - successful_refunds_total).quantize(Decimal("0.01"))
    remaining_payment_amount = max(
        (order.total_amount - net_paid_total).quantize(Decimal("0.01")),
        Decimal("0.00"),
    )
    order.payment_operations = payments
    order.successful_charges = successful_charges
    order.latest_successful_operation = successful_operations[0] if successful_operations else None
    order.latest_successful_charge = successful_charges[0] if successful_charges else None
    order.latest_successful_refund = successful_refunds[0] if successful_refunds else None
    order.successful_charges_total = successful_charges_total
    order.successful_refunds_total = successful_refunds_total
    order.net_paid_total = net_paid_total
    order.remaining_payment_amount = remaining_payment_amount
    order.has_partial_payment = successful_charges_total > Decimal("0.00") and remaining_payment_amount > Decimal(
        "0.00"
    )
    order.has_split_payment = len(successful_charges) > 1
    order.has_partial_refund = (
        successful_refunds_total > Decimal("0.00")
        and order.payment_status != CustomerOrder.PaymentStatus.REFUNDED
    )
    order.can_capture_payment = (
        order.source == CustomerOrder.Source.BACKOFFICE
        and order.status != CustomerOrder.Status.CANCELLED
        and order.payment_status != CustomerOrder.PaymentStatus.REFUNDED
        and remaining_payment_amount > Decimal("0.00")
    )
    order.can_refund = (
        order.source == CustomerOrder.Source.BACKOFFICE
        and order.payment_status == CustomerOrder.PaymentStatus.PAID
        and order.latest_successful_charge is not None
        and any(item.active_quantity > 0 for item in order.items.all())
    )
    order.can_cancel = (
        order.source == CustomerOrder.Source.BACKOFFICE
        and order.status in {CustomerOrder.Status.NEW, CustomerOrder.Status.PAID}
        and any(item.active_quantity > 0 for item in order.items.all())
    )
    return order


def _attach_orders_payment_state(orders):
    return [_attach_order_payment_state(order) for order in orders]


def _render_tabular_csv(filename, sections):
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response.write("\ufeff")
    writer = csv.writer(response)

    for section in sections:
        writer.writerow([section["title"]])
        writer.writerow(section["headers"])
        for row in section["rows"]:
            writer.writerow(row)
        writer.writerow([])

    return response


def _render_tabular_xlsx(filename, sections):
    from openpyxl import Workbook

    def normalize_value(value):
        if isinstance(value, Decimal):
            return float(value)
        if isinstance(value, str):
            normalized = value.strip()
            if normalized:
                unsigned = normalized.removeprefix("-")
                if unsigned.replace(".", "", 1).isdigit():
                    return float(Decimal(normalized))
        return value

    workbook = Workbook()
    default_sheet = workbook.active
    workbook.remove(default_sheet)

    for section in sections:
        sheet = workbook.create_sheet(title=section["title"][:31])
        sheet.append([section["title"]])
        sheet.append([])
        sheet.append(section["headers"])
        for row in section["rows"]:
            normalized_row = [normalize_value(value) for value in row]
            sheet.append(normalized_row)

        for column in sheet.columns:
            max_length = max((len(str(cell.value)) for cell in column if cell.value is not None), default=0)
            sheet.column_dimensions[column[0].column_letter].width = min(max(max_length + 2, 12), 36)

    buffer = BytesIO()
    workbook.save(buffer)
    buffer.seek(0)

    response = HttpResponse(
        buffer.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


def _render_report_csv(filename, sections):
    return _render_tabular_csv(filename, sections)


def _render_report_xlsx(filename, sections):
    return _render_tabular_xlsx(filename, sections)


def _build_menu_export_sections(categories, menu_items, ingredients):
    recipe_rows = []
    for item in menu_items:
        for recipe_item in item.recipe_card:
            recipe_rows.append(
                [
                    item.category.name,
                    item.name,
                    recipe_item.ingredient.name,
                    recipe_item.quantity,
                    recipe_item.unit,
                    _yes_no(recipe_item.ingredient.is_active),
                    recipe_item.ingredient.available_quantity,
                    recipe_item.ingredient.expired_quantity,
                ]
            )

    return [
        {
            "title": "Категории",
            "headers": [
                "Категория",
                "Активна",
                "Порядок",
                "Описание",
                "Позиции",
                "Опубликовано",
                "Стоп-лист",
            ],
            "rows": [
                [
                    category.name,
                    _yes_no(category.is_active),
                    category.sort_order,
                    category.description,
                    len(category.catalog_items),
                    category.published_count,
                    category.stop_list_count,
                ]
                for category in categories
            ],
        },
        {
            "title": "Позиции меню",
            "headers": [
                "Категория",
                "Позиция",
                "Цена",
                "Выход",
                "Время приготовления",
                "Опубликована",
                "Витрина",
                "Ручной стоп-лист",
                "В стоп-листе",
                "Доступно порций",
                "Ккал",
                "Белки",
                "Жиры",
                "Углеводы",
                "Причины стоп-листа",
                "Описание",
            ],
            "rows": [
                [
                    item.category.name,
                    item.name,
                    item.price,
                    item.output_weight,
                    item.preparation_time_minutes,
                    _yes_no(item.is_published),
                    _yes_no(item.is_featured),
                    _yes_no(item.manual_stop_list),
                    _yes_no(item.is_on_stop_list),
                    item.available_portions,
                    item.calories,
                    item.proteins,
                    item.fats,
                    item.carbs,
                    " | ".join(item.stop_list_reason_labels),
                    item.description,
                ]
                for item in menu_items
            ],
        },
        {
            "title": "Техкарты",
            "headers": [
                "Категория",
                "Позиция",
                "Ингредиент",
                "Количество на порцию",
                "Единица",
                "Ингредиент активен",
                "Доступно",
                "Просрочено",
            ],
            "rows": recipe_rows,
        },
        {
            "title": "Ингредиенты",
            "headers": [
                "Ингредиент",
                "Единица",
                "Активен",
                "Поставщик",
                "Ккал",
                "Белки",
                "Жиры",
                "Углеводы",
                "Минимум",
                "Срок хранения, дней",
                "Доступно",
                "Просрочено",
                "Комментарий",
            ],
            "rows": [
                [
                    ingredient.name,
                    ingredient.get_unit_display(),
                    _yes_no(ingredient.is_active),
                    ingredient.preferred_supplier.name if ingredient.preferred_supplier else "",
                    ingredient.calories_per_100_units,
                    ingredient.proteins_per_100_units,
                    ingredient.fats_per_100_units,
                    ingredient.carbs_per_100_units,
                    ingredient.min_stock_level,
                    ingredient.shelf_life_days,
                    ingredient.available_quantity,
                    ingredient.expired_quantity,
                    ingredient.notes,
                ]
                for ingredient in ingredients
            ],
        },
    ]


def _build_inventory_export_sections(ingredients, stop_list_items):
    low_stock_ingredients = [ingredient for ingredient in ingredients if ingredient.is_active and ingredient.is_below_min_stock]
    batches = list(
        StockBatch.objects.select_related("ingredient")
        .order_by("ingredient__name", "expires_at", "received_at", "id")
    )
    movements = list(
        StockMovement.objects.select_related("ingredient", "batch", "created_by", "order")
        .order_by("-created_at", "-id")[:250]
    )

    return [
        {
            "title": "Остатки",
            "headers": [
                "Ингредиент",
                "Активен",
                "Единица",
                "Доступно",
                "Просрочено",
                "Минимум",
                "Ниже минимума",
                "Рекомендуемое пополнение",
                "Поставщик",
            ],
            "rows": [
                [
                    ingredient.name,
                    _yes_no(ingredient.is_active),
                    ingredient.get_unit_display(),
                    ingredient.available_quantity,
                    ingredient.expired_quantity,
                    ingredient.min_stock_level,
                    _yes_no(ingredient.is_below_min_stock if ingredient.is_active else False),
                    _replenishment_quantity(ingredient) if ingredient.is_active else Decimal("0.00"),
                    ingredient.preferred_supplier.name if ingredient.preferred_supplier else "",
                ]
                for ingredient in ingredients
            ],
        },
        {
            "title": "Дефицит",
            "headers": [
                "Ингредиент",
                "Доступно",
                "Минимум",
                "Рекомендуемое пополнение",
                "Единица",
            ],
            "rows": [
                [
                    ingredient.name,
                    ingredient.available_quantity,
                    ingredient.min_stock_level,
                    _replenishment_quantity(ingredient),
                    ingredient.get_unit_display(),
                ]
                for ingredient in low_stock_ingredients
            ],
        },
        {
            "title": "Партии",
            "headers": [
                "Ингредиент",
                "Код партии",
                "Поставщик",
                "Приход",
                "Остаток",
                "Годен до",
                "Просрочена",
                "Комментарий",
            ],
            "rows": [
                [
                    batch.ingredient.name,
                    batch.batch_code,
                    batch.supplier,
                    batch.quantity_received,
                    batch.quantity_remaining,
                    batch.expires_at.isoformat(),
                    _yes_no(batch.is_expired),
                    batch.notes,
                ]
                for batch in batches
            ],
        },
        {
            "title": "Стоп-лист",
            "headers": ["Категория", "Позиция", "Причины"],
            "rows": [
                [item.category.name, item.name, " | ".join(item.stop_list_reason_labels)]
                for item in stop_list_items
            ],
        },
        {
            "title": "Движения",
            "headers": [
                "Дата",
                "Тип движения",
                "Ингредиент",
                "Количество",
                "Единица",
                "Партия",
                "Заказ",
                "Сотрудник",
                "Комментарий",
            ],
            "rows": [
                [
                    timezone.localtime(movement.created_at).strftime("%Y-%m-%d %H:%M"),
                    movement.get_movement_type_display(),
                    movement.ingredient.name,
                    movement.quantity,
                    movement.ingredient.get_unit_display(),
                    movement.batch.batch_code if movement.batch else "",
                    movement.order.order_number if movement.order else "",
                    movement.created_by.get_username() if movement.created_by else "",
                    movement.note,
                ]
                for movement in movements
            ],
        },
    ]


def _build_procurement_export_sections(ingredients, selected_supplier, supplier_snapshots, unassigned_low_stock_ingredients):
    scoped_ingredients = list(ingredients)
    scoped_supplier_snapshots = list(supplier_snapshots)
    scoped_unassigned_rows = list(unassigned_low_stock_ingredients)
    if selected_supplier is not None:
        scoped_ingredients = [
            ingredient for ingredient in ingredients if ingredient.preferred_supplier_id == selected_supplier.pk
        ]
        scoped_supplier_snapshots = [
            snapshot
            for snapshot in supplier_snapshots
            if snapshot["supplier"].pk == selected_supplier.pk
        ]
        scoped_unassigned_rows = []

    low_stock_rows = [
        {
            "ingredient": ingredient,
            "recommended_quantity": _replenishment_quantity(ingredient),
        }
        for ingredient in scoped_ingredients
        if ingredient.is_active and ingredient.is_below_min_stock
    ]

    purchase_orders = PurchaseOrder.objects.select_related("supplier", "created_by").prefetch_related(
        "items__ingredient"
    )
    if selected_supplier is not None:
        purchase_orders = purchase_orders.filter(supplier=selected_supplier)
    purchase_orders = list(purchase_orders.order_by("status", "-created_at", "-id"))

    purchase_order_item_rows = []
    for purchase_order in purchase_orders:
        for item in purchase_order.items.all():
            purchase_order_item_rows.append(
                [
                    purchase_order.number,
                    purchase_order.supplier.name,
                    purchase_order.get_status_display(),
                    item.ingredient.name,
                    item.quantity,
                    item.ingredient.get_unit_display(),
                    purchase_order.expected_for.isoformat() if purchase_order.expected_for else "",
                    _format_local_datetime(purchase_order.received_at),
                ]
            )

    return [
        {
            "title": "Сводка",
            "headers": ["Показатель", "Значение"],
            "rows": [
                [
                    "Фильтр поставщика",
                    selected_supplier.name if selected_supplier is not None else "Все поставщики",
                ],
                ["Ингредиентов в контуре", len(scoped_ingredients)],
                ["Поставщиков в контуре", len(scoped_supplier_snapshots)],
                ["Нужно пополнить", len(low_stock_rows)],
                ["Без поставщика", len(scoped_unassigned_rows)],
                ["Заказов всего", len(purchase_orders)],
                [
                    "Ожидают поставки",
                    sum(1 for order in purchase_orders if order.status == PurchaseOrder.Status.PENDING),
                ],
                [
                    "Принято на склад",
                    sum(1 for order in purchase_orders if order.status == PurchaseOrder.Status.RECEIVED),
                ],
            ],
        },
        {
            "title": "Поставщики",
            "headers": [
                "Поставщик",
                "Срок поставки, дней",
                "Ингредиентов",
                "Нужно пополнить",
                "Ожидают поставки",
                "Принято",
                "Просрочено",
                "Нужно внимание",
            ],
            "rows": [
                [
                    snapshot["supplier"].name,
                    snapshot["supplier"].lead_time_days,
                    snapshot["assigned_ingredients_count"],
                    snapshot["low_stock_ingredients_count"],
                    snapshot["pending_orders_count"],
                    snapshot["received_orders_count"],
                    snapshot["overdue_orders_count"],
                    _yes_no(snapshot["needs_attention"]),
                ]
                for snapshot in scoped_supplier_snapshots
            ],
        },
        {
            "title": "Пополнение",
            "headers": [
                "Ингредиент",
                "Доступно",
                "Минимум",
                "Рекомендуется заказать",
                "Единица",
                "Поставщик",
            ],
            "rows": [
                [
                    row["ingredient"].name,
                    row["ingredient"].available_quantity,
                    row["ingredient"].min_stock_level,
                    row["recommended_quantity"],
                    row["ingredient"].get_unit_display(),
                    row["ingredient"].preferred_supplier.name if row["ingredient"].preferred_supplier else "",
                ]
                for row in low_stock_rows
            ],
        },
        {
            "title": "Без поставщика",
            "headers": ["Ингредиент", "Доступно", "Минимум", "Рекомендуется заказать", "Единица"],
            "rows": [
                [
                    row["ingredient"].name,
                    row["ingredient"].available_quantity,
                    row["ingredient"].min_stock_level,
                    row["recommended_quantity"],
                    row["ingredient"].get_unit_display(),
                ]
                for row in scoped_unassigned_rows
            ],
        },
        {
            "title": "Заказы",
            "headers": [
                "Номер",
                "Поставщик",
                "Статус",
                "Создан",
                "Ожидается",
                "Принят",
                "Позиций",
                "Объем",
                "Создал",
                "Комментарий",
            ],
            "rows": [
                [
                    order.number,
                    order.supplier.name,
                    order.get_status_display(),
                    _format_local_datetime(order.created_at),
                    order.expected_for.isoformat() if order.expected_for else "",
                    _format_local_datetime(order.received_at),
                    order.positions_count,
                    order.total_quantity,
                    order.created_by.get_username() if order.created_by else "",
                    order.comment,
                ]
                for order in purchase_orders
            ],
        },
        {
            "title": "Строки заказа",
            "headers": [
                "Заказ",
                "Поставщик",
                "Статус",
                "Ингредиент",
                "Количество",
                "Единица",
                "Ожидается",
                "Принят",
            ],
            "rows": purchase_order_item_rows,
        },
    ]


def _build_shift_open_export_sections(active_shifts, active_shift_summary):
    shift_sessions = list(
        ShiftSession.objects.select_related("opened_by")
        .prefetch_related("assigned_staff__employee_profile", "cash_operations")
        .order_by("status", "-started_at", "-id")
    )
    cash_operations = list(
        ShiftCashOperation.objects.select_related("shift_session", "created_by").order_by("-created_at", "-id")
    )

    def assigned_staff_names(shift_session):
        if shift_session.assigned_staff_summary:
            return ", ".join(item["name"] for item in shift_session.assigned_staff_summary)
        return ", ".join(_staff_display_name(user) for user in shift_session.assigned_staff.all())

    return [
        {
            "title": "Сводка",
            "headers": ["Показатель", "Значение"],
            "rows": [
                ["Активных смен", active_shift_summary["active_count"]],
                ["Сотрудников в активных сменах", active_shift_summary["team_members_count"]],
                ["Старт кассы", active_shift_summary["opening_cash_total"]],
                ["Кассовые операции", active_shift_summary["cash_operations_total"]],
                ["Первый старт", _format_local_datetime(active_shift_summary["started_at"])],
            ],
        },
        {
            "title": "Активные смены",
            "headers": [
                "Номер",
                "Статус",
                "Начало",
                "Старт кассы",
                "Сотрудников",
                "Открыл",
                "Состав смены",
                "Комментарий",
            ],
            "rows": [
                [
                    shift.number,
                    shift.get_status_display(),
                    _format_local_datetime(shift.started_at),
                    shift.opening_cash_amount,
                    shift.assigned_staff.count(),
                    shift.opened_by_name,
                    assigned_staff_names(shift),
                    shift.comment,
                ]
                for shift in active_shifts
            ],
        },
        {
            "title": "История смен",
            "headers": [
                "Номер",
                "Статус",
                "Начало",
                "Закрыта",
                "Старт кассы",
                "Сотрудников",
                "Открыл",
                "Состав смены",
                "Комментарий",
            ],
            "rows": [
                [
                    shift.number,
                    shift.get_status_display(),
                    _format_local_datetime(shift.started_at),
                    _format_local_datetime(shift.closed_at),
                    shift.opening_cash_amount,
                    shift.assigned_staff.count(),
                    shift.opened_by_name,
                    assigned_staff_names(shift),
                    shift.comment,
                ]
                for shift in shift_sessions
            ],
        },
        {
            "title": "Кассовые операции",
            "headers": [
                "Дата",
                "Смена",
                "Тип операции",
                "Сумма",
                "Delta",
                "Сотрудник",
                "Комментарий",
            ],
            "rows": [
                [
                    _format_local_datetime(operation.created_at),
                    operation.shift_session.number,
                    operation.get_operation_type_display(),
                    operation.amount,
                    (
                        operation.amount * _cash_operation_sign(operation.operation_type)
                    ).quantize(Decimal("0.01")),
                    operation.created_by.get_username() if operation.created_by else "",
                    operation.note,
                ]
                for operation in cash_operations
            ],
        },
    ]


def _build_shift_close_export_sections(
    active_shift_sessions,
    selected_shift,
    preview_started_at,
    preview_closed_at,
    selected_stocktake,
    preview_snapshot,
):
    closures = list(
        ShiftClosure.objects.select_related("shift_session", "opened_by", "closed_by", "stocktake_session").order_by(
            "-closed_at",
            "-id",
        )
    )
    sections = [
        {
            "title": "Сводка",
            "headers": ["Показатель", "Значение"],
            "rows": [
                ["Открытых смен", len(active_shift_sessions)],
                ["Закрытий смен", len(closures)],
                ["Выбранная смена", selected_shift.number if selected_shift is not None else ""],
                [
                    "Preview периода",
                    (
                        f"{_format_local_datetime(preview_started_at)} - {_format_local_datetime(preview_closed_at)}"
                        if preview_started_at and preview_closed_at
                        else ""
                    ),
                ],
                [
                    "Итоговая инвентаризация",
                    selected_stocktake.number if selected_stocktake is not None else "",
                ],
            ],
        },
        {
            "title": "Открытые смены",
            "headers": [
                "Номер",
                "Начало",
                "Старт кассы",
                "Открыл",
                "Сотрудников",
                "Комментарий",
            ],
            "rows": [
                [
                    shift.number,
                    _format_local_datetime(shift.started_at),
                    shift.opening_cash_amount,
                    shift.opened_by_name,
                    shift.assigned_staff.count(),
                    shift.comment,
                ]
                for shift in active_shift_sessions
            ],
        },
    ]

    if preview_snapshot is not None:
        summary = preview_snapshot["summary"]
        preview_top_item = preview_snapshot["top_menu_items"][0] if preview_snapshot["top_menu_items"] else None
        preview_staff_rows = [
            ["Состав смены", item["name"], item["role_label"], "", "", ""]
            for item in preview_snapshot["assigned_staff_summary"]
        ]
        preview_staff_rows.extend(
            [
                [
                    "Стойка",
                    item["name"],
                    item["role_label"],
                    item["orders_count"],
                    item["paid_orders_count"],
                    item["revenue_total"],
                ]
                for item in preview_snapshot["desk_staff_summary"]
            ]
        )
        preview_staff_rows.extend(
            [
                [
                    "Кухня",
                    item["name"],
                    item["role_label"],
                    item["orders_count"],
                    item["paid_orders_count"],
                    item["handled_total"],
                ]
                for item in preview_snapshot["kitchen_staff_summary"]
            ]
        )
        sections.extend(
            [
                {
                    "title": "Preview",
                    "headers": ["Показатель", "Значение"],
                    "rows": [
                        ["Смена", selected_shift.number if selected_shift is not None else ""],
                        [
                            "Период",
                            (
                                f"{_format_local_datetime(preview_started_at)} - {_format_local_datetime(preview_closed_at)}"
                                if preview_started_at and preview_closed_at
                                else ""
                            ),
                        ],
                        [
                            "Инвентаризация",
                            selected_stocktake.number if selected_stocktake is not None else "",
                        ],
                        ["Заказы", summary["orders_count"]],
                        ["Оплаченные", summary["paid_orders_count"]],
                        ["Не оплаченные", summary["pending_payment_orders_count"]],
                        ["Возвраты", summary["refunded_orders_count"]],
                        ["Выручка", summary["revenue_total"]],
                        ["Средний чек", summary["average_check"]],
                        ["Наличные продажи", summary["cash_sales_total"]],
                        ["Безналичные продажи", summary["cashless_sales_total"]],
                        ["Операции кассы", summary["cash_operations_total"]],
                        ["Расчетная касса", summary["expected_cash_amount"]],
                        ["Фактическая касса", summary["actual_cash_amount"]],
                        ["Расхождение кассы", summary["cash_variance_amount"]],
                        ["Списаний", summary["writeoff_events_count"]],
                        ["Строк с расхождениями", summary["stocktake_discrepancy_lines_count"]],
                        [
                            "Топ-позиция",
                            preview_top_item["menu_item_name"] if preview_top_item is not None else "",
                        ],
                    ],
                },
                {
                    "title": "Preview оплаты",
                    "headers": [
                        "Способ",
                        "Влияет на кассу",
                        "Оплачено заказов",
                        "Оплачено",
                        "Возвратов",
                        "Возвращено",
                        "Итого",
                    ],
                    "rows": [
                        [
                            item["label"],
                            _yes_no(item["affects_cash"]),
                            item["paid_orders_count"],
                            item["paid_total"],
                            item["refunded_orders_count"],
                            item["refunded_total"],
                            item["net_total"],
                        ]
                        for item in preview_snapshot["payment_method_summary"]
                    ],
                },
                {
                    "title": "Preview касса",
                    "headers": [
                        "Операция",
                        "Количество",
                        "Вход",
                        "Выход",
                        "Delta",
                    ],
                    "rows": [
                        [
                            item["label"],
                            item["operations_count"],
                            item["incoming_total"],
                            item["outgoing_total"],
                            item["delta_total"],
                        ]
                        for item in preview_snapshot["cash_operation_summary"]
                    ],
                },
                {
                    "title": "Preview меню",
                    "headers": ["Позиция", "Количество", "Выручка"],
                    "rows": [
                        [
                            item["menu_item_name"],
                            item["total_quantity"],
                            item["total_revenue"],
                        ]
                        for item in preview_snapshot["top_menu_items"]
                    ],
                },
                {
                    "title": "Preview персонал",
                    "headers": [
                        "Контур",
                        "Сотрудник",
                        "Роль",
                        "Заказов",
                        "Оплачено",
                        "Сумма",
                    ],
                    "rows": preview_staff_rows,
                },
            ]
        )

    sections.append(
        {
            "title": "Закрытия",
            "headers": [
                "Номер",
                "Смена",
                "Начало",
                "Закрыта",
                "Открыл",
                "Закрыл",
                "Заказов",
                "Оплачено",
                "Выручка",
                "Наличные",
                "Факт кассы",
                "Расхождение",
                "Инвентаризация",
                "Топ-позиция",
            ],
            "rows": [
                [
                    closure.number,
                    closure.shift_session.number if closure.shift_session else "",
                    _format_local_datetime(closure.started_at),
                    _format_local_datetime(closure.closed_at),
                    closure.opened_by_name,
                    closure.closed_by_name,
                    closure.orders_count,
                    closure.paid_orders_count,
                    closure.revenue_total,
                    closure.cash_sales_total,
                    closure.actual_cash_amount,
                    closure.cash_variance_amount,
                    closure.stocktake_session.number if closure.stocktake_session else "",
                    closure.top_menu_item_name,
                ]
                for closure in closures
            ],
        }
    )
    return sections


def _build_stocktake_export_sections(date_from, date_to, stocktake_report):
    summary = stocktake_report["summary"]
    sessions = stocktake_report["sessions"]
    discrepancy_rows = stocktake_report["discrepancy_rows"]
    return [
        {
            "title": "Сводка",
            "headers": ["Показатель", "Значение"],
            "rows": [
                ["Период", f"{date_from.isoformat()} - {date_to.isoformat()}"],
                ["Инвентаризаций", summary["sessions_count"]],
                ["Закрытий смены", summary["shift_close_sessions_count"]],
                ["Строк с расхождениями", summary["discrepancy_lines_count"]],
                ["Недостачи", summary["shortage_lines_count"]],
                ["Излишки", summary["surplus_lines_count"]],
            ],
        },
        {
            "title": "Причины",
            "headers": ["Причина", "Строк", "Недостача", "Излишек", "Единица"],
            "rows": [
                [
                    item["label"],
                    item["lines_count"],
                    item["shortage_total"],
                    item["surplus_total"],
                    item["unit_label"],
                ]
                for item in stocktake_report["reasons_summary"]
            ],
        },
        {
            "title": "Ингредиенты",
            "headers": ["Ингредиент", "Строк", "Недостача", "Излишек", "Единица"],
            "rows": [
                [
                    item["ingredient_name"],
                    item["lines_count"],
                    item["shortage_total"],
                    item["surplus_total"],
                    item["unit_label"],
                ]
                for item in stocktake_report["top_discrepancy_ingredients"]
            ],
        },
        {
            "title": "Сессии",
            "headers": [
                "Номер",
                "Применена",
                "Сотрудник",
                "Закрытие смены",
                "Статус",
                "Строк",
                "С расхождениями",
                "Комментарий",
            ],
            "rows": [
                [
                    session.number,
                    _format_local_datetime(session.applied_at),
                    session.created_by.get_username() if session.created_by else "",
                    _yes_no(session.is_shift_close),
                    session.get_status_display(),
                    session.lines.count(),
                    sum(1 for line in session.lines.all() if line.difference_quantity != Decimal("0.00")),
                    session.comment,
                ]
                for session in sessions
            ],
        },
        {
            "title": "Расхождения",
            "headers": [
                "Сессия",
                "Дата",
                "Сотрудник",
                "Закрытие смены",
                "Ингредиент",
                "Системно",
                "Факт",
                "Разница",
                "Единица",
                "Причина",
                "Комментарий",
            ],
            "rows": [
                [
                    row["session_number"],
                    _format_local_datetime(row["applied_at"]),
                    row["created_by"],
                    _yes_no(row["is_shift_close"]),
                    row["ingredient_name"],
                    row["expected_quantity"],
                    row["actual_quantity"],
                    row["difference_quantity"],
                    row["unit_label"],
                    row["reason_label"],
                    row["note"],
                ]
                for row in discrepancy_rows
            ],
        },
    ]


def _build_order_create_export_sections(categories, menu_items):
    backoffice_orders = list(
        CustomerOrder.objects.filter(source=CustomerOrder.Source.BACKOFFICE)
        .select_related("created_by", "kitchen_actor")
        .prefetch_related("items")
        .order_by("-created_at", "-id")
    )
    total_revenue = sum((order.total_amount for order in backoffice_orders), Decimal("0.00")).quantize(
        Decimal("0.01")
    )
    paid_orders_count = sum(
        1 for order in backoffice_orders if order.payment_status == CustomerOrder.PaymentStatus.PAID
    )
    pending_orders_count = sum(
        1
        for order in backoffice_orders
        if order.payment_status == CustomerOrder.PaymentStatus.PENDING
        and order.status != CustomerOrder.Status.CANCELLED
    )
    recipe_rows = []
    for item in menu_items:
        for recipe_item in item.recipe_items.select_related("ingredient").all():
            recipe_rows.append(
                [
                    item.category.name,
                    item.name,
                    recipe_item.ingredient.name,
                    recipe_item.quantity,
                    recipe_item.ingredient.get_unit_display(),
                ]
            )

    order_item_rows = []
    for order in backoffice_orders:
        for item in order.items.all():
            order_item_rows.append(
                [
                    order.order_number,
                    item.menu_item_name,
                    item.active_quantity,
                    item.unit_price,
                    item.line_total,
                ]
            )

    return [
        {
            "title": "Сводка",
            "headers": ["Показатель", "Значение"],
            "rows": [
                ["Категорий меню", len(categories)],
                ["Позиции доступны", sum(1 for item in menu_items if not item.is_on_stop_list)],
                ["Позиции в стоп-листе", sum(1 for item in menu_items if item.is_on_stop_list)],
                ["Внутренних заказов", len(backoffice_orders)],
                ["Оплаченных заказов", paid_orders_count],
                ["Ждут оплаты", pending_orders_count],
                ["Сумма заказов", total_revenue],
            ],
        },
        {
            "title": "Меню",
            "headers": [
                "Категория",
                "Позиция",
                "Цена",
                "Доступно порций",
                "Ккал",
                "Белки",
                "Жиры",
                "Углеводы",
                "В стоп-листе",
                "Причины стоп-листа",
            ],
            "rows": [
                [
                    item.category.name,
                    item.name,
                    item.price,
                    item.available_portions,
                    item.calories,
                    item.proteins,
                    item.fats,
                    item.carbs,
                    _yes_no(item.is_on_stop_list),
                    " | ".join(item.stop_list_reason_labels),
                ]
                for item in menu_items
            ],
        },
        {
            "title": "Техкарты",
            "headers": ["Категория", "Позиция", "Ингредиент", "Количество", "Единица"],
            "rows": recipe_rows,
        },
        {
            "title": "Заказы",
            "headers": [
                "Номер",
                "Дата",
                "Клиент",
                "Телефон",
                "Статус",
                "Оплата",
                "Способ оплаты",
                "Сумма",
                "Стойка",
                "Кухня",
                "Комментарий",
            ],
            "rows": [
                [
                    order.order_number,
                    _format_local_datetime(order.created_at),
                    order.customer_name,
                    order.phone,
                    order.get_status_display(),
                    order.get_payment_status_display(),
                    order.get_payment_method_display() if order.payment_method else "",
                    order.total_amount,
                    order.created_by.get_username() if order.created_by else "",
                    order.kitchen_actor.get_username() if order.kitchen_actor else "",
                    order.comment,
                ]
                for order in backoffice_orders
            ],
        },
        {
            "title": "Строки заказа",
            "headers": ["Заказ", "Позиция", "Активно", "Цена", "Сумма"],
            "rows": order_item_rows,
        },
    ]


def _build_kitchen_export_sections(active_orders, completed_orders):
    active_orders = list(active_orders)
    completed_orders = list(completed_orders)
    active_order_item_rows = []
    for order in active_orders:
        for item in order.items.all():
            if item.active_quantity <= 0:
                continue
            active_order_item_rows.append(
                [
                    order.order_number,
                    order.get_status_display(),
                    item.menu_item_name,
                    item.active_quantity,
                    item.line_total,
                ]
            )

    completed_order_item_rows = []
    for order in completed_orders:
        for item in order.items.all():
            completed_order_item_rows.append(
                [
                    order.order_number,
                    _format_local_datetime(order.updated_at),
                    item.menu_item_name,
                    item.quantity,
                    item.line_total,
                ]
            )

    return [
        {
            "title": "Сводка",
            "headers": ["Показатель", "Значение"],
            "rows": [
                ["Активных заказов", len(active_orders)],
                [
                    "Ждут оплаты",
                    sum(
                        1
                        for order in active_orders
                        if order.payment_status == CustomerOrder.PaymentStatus.PENDING
                    ),
                ],
                [
                    "Готовятся",
                    sum(1 for order in active_orders if order.status == CustomerOrder.Status.PREPARING),
                ],
                ["Готовы к выдаче", sum(1 for order in active_orders if order.status == CustomerOrder.Status.READY)],
                ["Недавно завершены", len(completed_orders)],
            ],
        },
        {
            "title": "Активная очередь",
            "headers": [
                "Номер",
                "Источник",
                "Статус",
                "Оплата",
                "Способ оплаты",
                "Сумма",
                "Создан",
                "Клиент",
                "Стойка",
                "Кухня",
                "Комментарий",
            ],
            "rows": [
                [
                    order.order_number,
                    order.get_source_display(),
                    order.get_status_display(),
                    order.get_payment_status_display(),
                    order.get_payment_method_display() if order.payment_method else "",
                    order.total_amount,
                    _format_local_datetime(order.created_at),
                    order.customer_name,
                    order.created_by.get_username() if order.created_by else "",
                    order.kitchen_actor.get_username() if order.kitchen_actor else "",
                    order.comment,
                ]
                for order in active_orders
            ],
        },
        {
            "title": "Позиции в работе",
            "headers": ["Заказ", "Статус", "Позиция", "Количество", "Сумма"],
            "rows": active_order_item_rows,
        },
        {
            "title": "Завершенные",
            "headers": [
                "Номер",
                "Источник",
                "Обновлен",
                "Клиент",
                "Сумма",
                "Способ оплаты",
                "Кухня",
            ],
            "rows": [
                [
                    order.order_number,
                    order.get_source_display(),
                    _format_local_datetime(order.updated_at),
                    order.customer_name,
                    order.total_amount,
                    order.get_payment_method_display() if order.payment_method else "",
                    order.kitchen_actor.get_username() if order.kitchen_actor else "",
                ]
                for order in completed_orders
            ],
        },
        {
            "title": "Позиции выданы",
            "headers": ["Заказ", "Обновлен", "Позиция", "Количество", "Сумма"],
            "rows": completed_order_item_rows,
        },
    ]


def _order_print_queryset():
    order_items_queryset = CustomerOrderItem.objects.select_related("menu_item__category").order_by("id")
    payment_queryset = OrderPayment.objects.select_related("processed_by").order_by("-processed_at", "-id")
    return CustomerOrder.objects.select_related(
        "created_by__employee_profile",
        "kitchen_actor__employee_profile",
    ).prefetch_related(
        Prefetch("items", queryset=order_items_queryset),
        Prefetch("payments", queryset=payment_queryset),
    )


def _build_order_print_payload(order):
    items = list(order.items.all())
    _attach_order_payment_state(order)
    payments = order.payment_operations
    successful_payments = [payment for payment in payments if payment.is_successful]
    latest_charge = order.latest_successful_charge
    latest_refund = order.latest_successful_refund
    total_quantity = sum((item.active_quantity for item in items), 0)
    original_total_quantity = sum((item.quantity for item in items), 0)
    total_calories = sum(
        (
            item.menu_item.calories * Decimal(str(item.active_quantity))
            for item in items
            if item.menu_item_id
        ),
        Decimal("0.00"),
    ).quantize(Decimal("0.01"))
    total_output_weight = sum(
        (
            item.menu_item.output_weight * Decimal(str(item.active_quantity))
            for item in items
            if item.menu_item_id
        ),
        Decimal("0.00"),
    ).quantize(Decimal("0.01"))
    return {
        "items": items,
        "items_count": len(items),
        "total_quantity": total_quantity,
        "original_total_quantity": original_total_quantity,
        "total_calories": total_calories,
        "total_output_weight": total_output_weight,
        "payments": payments,
        "payments_count": len(payments),
        "successful_payments_count": len(successful_payments),
        "latest_payment": latest_charge,
        "latest_charge": latest_charge,
        "latest_refund": latest_refund,
        "latest_successful_operation": order.latest_successful_operation,
        "successful_charges_total": order.successful_charges_total,
        "successful_refunds_total": order.successful_refunds_total,
        "net_paid_total": order.net_paid_total,
        "remaining_payment_amount": order.remaining_payment_amount,
        "has_split_payment": order.has_split_payment,
        "created_by_display": _staff_display_name(order.created_by),
        "kitchen_actor_display": _staff_display_name(order.kitchen_actor),
    }


def _completed_kitchen_orders(limit=6):
    completed_orders = list(
        CustomerOrder.objects.prefetch_related(
            "items",
            Prefetch(
                "payments",
                queryset=OrderPayment.objects.select_related("processed_by").order_by("-processed_at", "-id"),
            ),
        )
        .filter(status=CustomerOrder.Status.COMPLETED)
        .order_by("-updated_at", "-id")[:limit]
    )
    return _attach_orders_payment_state(completed_orders)


def _build_backoffice_order_create_live_context(request, *, menu_items=None):
    if menu_items is None:
        _categories, menu_items = _public_menu()

    order_number = _normalize_order_number(request.GET.get("order"))
    success_order = None
    if order_number:
        success_order = _order_print_queryset().filter(order_number=order_number).first()
        if success_order is not None:
            _attach_order_payment_state(success_order)

    return {
        "success_order": success_order,
        "recent_orders": _recent_orders(limit=6),
        "live_order_number": order_number,
        "backoffice_live_url": _build_live_url("backoffice_order_create_live", {"order": order_number}),
        "backoffice_live_ws_path": "/ws/backoffice/orders/",
        **_payment_ui_context(),
        **_dashboard_metrics(menu_items),
    }


def _build_backoffice_kitchen_live_context(*, menu_items=None):
    if menu_items is None:
        _categories, menu_items = _public_menu()

    active_orders = _active_kitchen_orders()
    completed_orders = _completed_kitchen_orders(limit=6)
    return {
        "active_orders": active_orders,
        "completed_orders": completed_orders,
        "pending_payment_count": sum(
            1 for order in active_orders if order.payment_status == CustomerOrder.PaymentStatus.PENDING
        ),
        "preparing_count": sum(1 for order in active_orders if order.status == CustomerOrder.Status.PREPARING),
        "backoffice_live_url": reverse("backoffice_kitchen_live"),
        "backoffice_live_ws_path": "/ws/backoffice/kitchen/",
        **_payment_ui_context(),
        **_dashboard_metrics(menu_items),
    }


def _render_backoffice_order_create_live_payload(request, *, menu_items=None):
    context = {
        "project_name": settings.PROJECT_NAME,
        **_build_backoffice_order_create_live_context(request, menu_items=menu_items),
        **_staff_ui_context(request),
    }
    return {
        "metrics": render_to_string(
            "core/partials/backoffice_order_metrics.html",
            context,
            request=request,
        ),
        "success_order": render_to_string(
            "core/partials/backoffice_order_success.html",
            context,
            request=request,
        ),
        "recent_orders": render_to_string(
            "core/partials/backoffice_recent_orders.html",
            context,
            request=request,
        ),
    }


def _render_backoffice_kitchen_live_payload(request, *, menu_items=None):
    context = {
        "project_name": settings.PROJECT_NAME,
        **_build_backoffice_kitchen_live_context(menu_items=menu_items),
        **_staff_ui_context(request),
    }
    return {
        "metrics": render_to_string(
            "core/partials/backoffice_kitchen_metrics.html",
            context,
            request=request,
        ),
        "active_orders": render_to_string(
            "core/partials/backoffice_kitchen_active_orders.html",
            context,
            request=request,
        ),
        "completed_orders": render_to_string(
            "core/partials/backoffice_kitchen_completed_orders.html",
            context,
            request=request,
        ),
    }


def _build_backoffice_overview_live_context(request, *, menu_items=None):
    if menu_items is None:
        categories, menu_items = _public_menu()
    else:
        categories, _menu_items = _public_menu()
    inventory_snapshot = _inventory_snapshot(limit=4)
    active_shifts = list(_active_shift_sessions())
    active_shift_analytics = _build_active_shift_analytics(active_shifts)
    return {
        "categories_count": len(categories),
        "recent_orders": _recent_orders(limit=5),
        "recent_action_logs": _recent_action_logs(limit=6),
        "recent_movements": inventory_snapshot["recent_movements"][:6],
        "low_stock_ingredients": inventory_snapshot["low_stock_ingredients"][:5],
        "expiring_batches": inventory_snapshot["expiring_batches"][:5],
        "active_shift_sessions": active_shifts,
        "active_shift_summary": _build_shift_open_summary(active_shifts),
        "active_shift_analytics": active_shift_analytics,
        "backoffice_live_url": reverse("backoffice_live"),
        "backoffice_live_ws_path": "/ws/backoffice/overview/",
        **_dashboard_metrics(menu_items),
    }


def _build_backoffice_reports_live_context(request, *, menu_items=None):
    if menu_items is None:
        _categories, menu_items = _public_menu()

    (
        report_filter_form,
        date_from,
        date_to,
        selected_source,
        selected_payment_method,
        selected_payment_scope,
    ) = _resolve_report_period(request)
    report_data = _build_reports(
        date_from,
        date_to,
        source=selected_source,
        payment_method=selected_payment_method,
        payment_scope=selected_payment_scope,
    )
    report_filter_summary = _build_report_filter_summary(
        selected_source,
        selected_payment_method,
        selected_payment_scope,
    )
    live_query = request.GET.copy()
    live_query.pop("export", None)
    return {
        "report_filter_form": report_filter_form,
        "date_from": date_from,
        "date_to": date_to,
        "selected_source": selected_source,
        "selected_payment_method": selected_payment_method,
        "selected_payment_scope": selected_payment_scope,
        "report_filter_summary": report_filter_summary,
        "report_presets": _build_report_presets(
            date_from,
            date_to,
            source=selected_source,
            payment_method=selected_payment_method,
            payment_scope=selected_payment_scope,
        ),
        "recent_action_logs": _recent_action_logs(limit=8),
        "backoffice_live_url": _build_live_url("backoffice_reports_live", live_query),
        "backoffice_live_ws_path": "/ws/backoffice/reports/",
        **report_data,
        **_dashboard_metrics(menu_items),
    }


def _build_backoffice_shift_open_live_context(request, *, menu_items=None):
    if menu_items is None:
        _categories, menu_items = _public_menu()

    active_shifts = list(_active_shift_sessions())
    shift_number = request.GET.get("shift", "").strip()
    success_shift = None
    if shift_number:
        success_shift = (
            ShiftSession.objects.select_related("opened_by")
            .prefetch_related("assigned_staff__employee_profile")
            .filter(number=shift_number)
            .first()
        )

    return {
        "active_shift_sessions": active_shifts,
        "active_shift_summary": _build_shift_open_summary(active_shifts),
        "success_shift": success_shift,
        "recent_shift_sessions": _recent_shift_sessions(limit=8),
        "recent_cash_operations": _recent_cash_operations(limit=8),
        "recent_action_logs": _recent_action_logs(limit=8),
        "backoffice_live_url": _build_live_url("backoffice_shift_open_live", {"shift": shift_number}),
        "backoffice_live_ws_path": "/ws/backoffice/shifts/",
        **_dashboard_metrics(menu_items),
    }


def _resolve_shift_close_state(request, *, data=None):
    active_shift_queryset = _active_shift_sessions()
    selected_shift = None
    if active_shift_queryset.exists():
        raw_shift_id = data.get("shift_session") if data else None
        selected_shift = (
            active_shift_queryset.filter(pk=raw_shift_id).first() if raw_shift_id else active_shift_queryset.first()
        )

    preview_closed_at = (
        _parse_local_datetime_or_default(
            data.get("closed_at") if data else None,
            timezone.localtime().replace(second=0, microsecond=0),
        )
        if selected_shift is not None
        else None
    )
    stocktake_queryset = _available_shift_close_stocktakes(selected_shift, preview_closed_at)
    form = ShiftCloseForm(
        data or None,
        shift_queryset=active_shift_queryset,
        stocktake_queryset=stocktake_queryset,
    )

    preview_started_at = selected_shift.started_at if selected_shift is not None else None
    if selected_shift is not None and form.is_valid():
        selected_shift = form.cleaned_data["shift_session"]
        preview_started_at = form.cleaned_data["started_at"]
        preview_closed_at = form.cleaned_data["closed_at"]
        selected_stocktake = form.cleaned_data["stocktake_session"]
        actual_cash_amount = form.cleaned_data["actual_cash_amount"]
    else:
        raw_stocktake_id = data.get("stocktake_session") if data else None
        selected_stocktake = (
            stocktake_queryset.filter(pk=raw_stocktake_id).first() if raw_stocktake_id else stocktake_queryset.first()
        )
        actual_cash_amount = _parse_decimal_or_none(data.get("actual_cash_amount")) if data else None

    preview_snapshot = (
        _build_shift_close_snapshot(
            selected_shift,
            preview_closed_at,
            stocktake_session=selected_stocktake,
            actual_cash_amount=actual_cash_amount,
        )
        if selected_shift is not None and preview_closed_at is not None
        else None
    )
    return {
        "form": form,
        "active_shift_sessions": list(active_shift_queryset),
        "selected_shift": selected_shift,
        "preview_started_at": preview_started_at,
        "preview_closed_at": preview_closed_at,
        "selected_stocktake": selected_stocktake,
        "preview_snapshot": preview_snapshot,
        "recent_shift_closures": _recent_shift_closures(limit=8),
        "recent_cash_operations": (
            _recent_cash_operations(limit=8, shift_session=selected_shift) if selected_shift is not None else []
        ),
    }


def _build_backoffice_shift_close_live_context(request, *, menu_items=None):
    if menu_items is None:
        _categories, menu_items = _public_menu()

    live_query = request.GET.copy()
    live_query.pop("export", None)
    live_context = _resolve_shift_close_state(request, data=request.GET or None)
    success_closure = None
    closure_number = request.GET.get("closure")
    if closure_number:
        success_closure = (
            ShiftClosure.objects.select_related(
                "shift_session",
                "opened_by",
                "closed_by",
                "stocktake_session",
            )
            .filter(number=closure_number)
            .first()
        )

    return {
        **live_context,
        "success_closure": success_closure,
        "backoffice_live_url": _build_live_url("backoffice_shift_close_live", live_query),
        "backoffice_live_ws_path": "/ws/backoffice/shifts/",
        **_dashboard_metrics(menu_items),
    }


def _render_backoffice_overview_live_payload(request, *, menu_items=None):
    context = {
        "project_name": settings.PROJECT_NAME,
        **_build_backoffice_overview_live_context(request, menu_items=menu_items),
        **_staff_ui_context(request),
    }
    return {
        "metrics": render_to_string(
            "core/partials/backoffice_overview_metrics.html",
            context,
            request=request,
        ),
        "current_shift": render_to_string(
            "core/partials/backoffice_overview_current_shift.html",
            context,
            request=request,
        ),
        "cash_analytics": render_to_string(
            "core/partials/backoffice_overview_cash_analytics.html",
            context,
            request=request,
        ),
        "side_panels": render_to_string(
            "core/partials/backoffice_overview_side_panels.html",
            context,
            request=request,
        ),
        "bottom_panels": render_to_string(
            "core/partials/backoffice_overview_bottom_panels.html",
            context,
            request=request,
        ),
    }


def _render_backoffice_reports_live_payload(request, *, menu_items=None):
    context = {
        "project_name": settings.PROJECT_NAME,
        **_build_backoffice_reports_live_context(request, menu_items=menu_items),
        **_staff_ui_context(request),
    }
    return {
        "summary": render_to_string(
            "core/partials/backoffice_reports_summary.html",
            context,
            request=request,
        ),
        "menu_sources": render_to_string(
            "core/partials/backoffice_reports_menu_sources.html",
            context,
            request=request,
        ),
        "payments_writeoffs": render_to_string(
            "core/partials/backoffice_reports_payments_writeoffs.html",
            context,
            request=request,
        ),
        "revenue_trends": render_to_string(
            "core/partials/backoffice_reports_revenue_trends.html",
            context,
            request=request,
        ),
        "ingredients_actions": render_to_string(
            "core/partials/backoffice_reports_ingredients_actions.html",
            context,
            request=request,
        ),
    }


def _render_backoffice_shift_open_live_payload(request, *, menu_items=None):
    context = {
        "project_name": settings.PROJECT_NAME,
        **_build_backoffice_shift_open_live_context(request, menu_items=menu_items),
        **_staff_ui_context(request),
    }
    return {
        "metrics": render_to_string(
            "core/partials/backoffice_shift_open_metrics.html",
            context,
            request=request,
        ),
        "success_shift": render_to_string(
            "core/partials/backoffice_shift_open_success.html",
            context,
            request=request,
        ),
        "active_shifts": render_to_string(
            "core/partials/backoffice_shift_open_active.html",
            context,
            request=request,
        ),
        "side_panels": render_to_string(
            "core/partials/backoffice_shift_open_side_panels.html",
            context,
            request=request,
        ),
    }


def _render_backoffice_shift_close_live_payload(request, *, menu_items=None):
    context = {
        "project_name": settings.PROJECT_NAME,
        **_build_backoffice_shift_close_live_context(request, menu_items=menu_items),
        **_staff_ui_context(request),
    }
    return {
        "preview_metrics": render_to_string(
            "core/partials/backoffice_shift_close_preview_metrics.html",
            context,
            request=request,
        ),
        "success_closure": render_to_string(
            "core/partials/backoffice_shift_close_success.html",
            context,
            request=request,
        ),
        "preview_snapshot": render_to_string(
            "core/partials/backoffice_shift_close_preview.html",
            context,
            request=request,
        ),
        "side_panels": render_to_string(
            "core/partials/backoffice_shift_close_side_panels.html",
            context,
            request=request,
        ),
    }


def _build_backoffice_stocktake_live_context(request, *, menu_items=None):
    if menu_items is None:
        _categories, menu_items = _public_menu()

    (
        report_filter_form,
        date_from,
        date_to,
        _selected_source,
        _selected_payment_method,
        _selected_payment_scope,
    ) = _resolve_report_period(request)
    stocktake_report = _build_stocktake_reports(date_from, date_to)
    session_number = request.GET.get("session", "").strip()
    success_session = None
    if session_number:
        success_session = (
            StocktakeSession.objects.select_related("created_by")
            .prefetch_related("lines__ingredient")
            .filter(number=session_number)
            .first()
        )

    return {
        "success_session": success_session,
        "report_filter_form": report_filter_form,
        "date_from": date_from,
        "date_to": date_to,
        "recent_stocktakes": _recent_stocktakes(limit=8),
        "recent_action_logs": _recent_action_logs(limit=8),
        "backoffice_live_url": _build_live_url(
            "backoffice_stocktake_live",
            {
                "session": session_number,
                "date_from": date_from.isoformat() if date_from else "",
                "date_to": date_to.isoformat() if date_to else "",
            },
        ),
        "backoffice_live_ws_path": "/ws/backoffice/stocktake/",
        **stocktake_report,
        **_dashboard_metrics(menu_items),
    }


def _build_backoffice_procurement_live_context(request, *, menu_items=None):
    if menu_items is None:
        _categories, menu_items = _public_menu()

    all_ingredients = list(
        Ingredient.objects.filter(is_active=True)
        .select_related("preferred_supplier")
        .prefetch_related("batches")
        .order_by("name")
    )
    selected_supplier = _resolve_procurement_supplier(request)
    success_purchase_order = None
    purchase_order_number = request.GET.get("po", "").strip()
    if purchase_order_number:
        success_purchase_order = (
            PurchaseOrder.objects.select_related("supplier", "created_by")
            .prefetch_related("items__ingredient")
            .filter(number=purchase_order_number)
            .first()
        )

    recent_purchase_orders = _recent_purchase_orders(limit=8)
    low_stock_ingredients = [ingredient for ingredient in all_ingredients if ingredient.is_below_min_stock]
    low_stock_rows = [
        {
            "ingredient": ingredient,
            "recommended_quantity": _replenishment_quantity(ingredient),
        }
        for ingredient in low_stock_ingredients
    ]
    supplier_snapshots, unassigned_low_stock_ingredients = _build_procurement_supplier_snapshots(
        all_ingredients
    )
    return {
        "success_purchase_order": success_purchase_order,
        "selected_supplier": selected_supplier,
        "suppliers_count": Supplier.objects.filter(is_active=True).count(),
        "pending_purchase_orders_count": PurchaseOrder.objects.filter(
            status=PurchaseOrder.Status.PENDING
        ).count(),
        "received_purchase_orders_count": PurchaseOrder.objects.filter(
            status=PurchaseOrder.Status.RECEIVED
        ).count(),
        "recent_purchase_orders": recent_purchase_orders,
        "low_stock_ingredients": low_stock_rows[:8],
        "unassigned_low_stock_ingredients": unassigned_low_stock_ingredients[:8],
        "supplier_snapshots": supplier_snapshots,
        "recent_action_logs": _recent_action_logs(limit=8),
        "backoffice_live_url": _build_live_url(
            "backoffice_procurement_live",
            {
                "supplier": selected_supplier.pk if selected_supplier else "",
                "po": purchase_order_number,
            },
        ),
        "backoffice_live_ws_path": "/ws/backoffice/procurement/",
        **_dashboard_metrics(menu_items),
    }


def _build_backoffice_inventory_live_context(*, menu_items=None):
    if menu_items is None:
        _categories, menu_items = _public_menu()

    inventory_snapshot = _inventory_snapshot(limit=8)
    return {
        "stop_list_items": [item for item in menu_items if item.is_on_stop_list],
        "recent_action_logs": _recent_action_logs(limit=8),
        "backoffice_live_url": reverse("backoffice_inventory_live"),
        "backoffice_live_ws_path": "/ws/backoffice/inventory/",
        **inventory_snapshot,
        **_dashboard_metrics(menu_items),
    }


def _render_backoffice_stocktake_live_payload(request, *, menu_items=None):
    context = {
        "project_name": settings.PROJECT_NAME,
        **_build_backoffice_stocktake_live_context(request, menu_items=menu_items),
        **_staff_ui_context(request),
    }
    return {
        "metrics": render_to_string(
            "core/partials/backoffice_stocktake_metrics.html",
            context,
            request=request,
        ),
        "success_session": render_to_string(
            "core/partials/backoffice_stocktake_success.html",
            context,
            request=request,
        ),
        "side_panels": render_to_string(
            "core/partials/backoffice_stocktake_side_panels.html",
            context,
            request=request,
        ),
        "report_body": render_to_string(
            "core/partials/backoffice_stocktake_report.html",
            context,
            request=request,
        ),
    }


def _render_backoffice_procurement_live_payload(request, *, menu_items=None):
    context = {
        "project_name": settings.PROJECT_NAME,
        **_build_backoffice_procurement_live_context(request, menu_items=menu_items),
        **_staff_ui_context(request),
    }
    return {
        "metrics": render_to_string(
            "core/partials/backoffice_procurement_metrics.html",
            context,
            request=request,
        ),
        "success_purchase_order": render_to_string(
            "core/partials/backoffice_procurement_success.html",
            context,
            request=request,
        ),
        "planning": render_to_string(
            "core/partials/backoffice_procurement_planning.html",
            context,
            request=request,
        ),
        "recent_purchase_orders": render_to_string(
            "core/partials/backoffice_procurement_recent_orders.html",
            context,
            request=request,
        ),
        "side_panels": render_to_string(
            "core/partials/backoffice_procurement_side_panels.html",
            context,
            request=request,
        ),
    }


def _render_backoffice_inventory_live_payload(request, *, menu_items=None):
    context = {
        "project_name": settings.PROJECT_NAME,
        **_build_backoffice_inventory_live_context(menu_items=menu_items),
        **_staff_ui_context(request),
    }
    return {
        "metrics": render_to_string(
            "core/partials/backoffice_inventory_metrics.html",
            context,
            request=request,
        ),
        "status_panels": render_to_string(
            "core/partials/backoffice_inventory_status_panels.html",
            context,
            request=request,
        ),
        "bottom_panels": render_to_string(
            "core/partials/backoffice_inventory_bottom_panels.html",
            context,
            request=request,
        ),
    }


def _render_backoffice_alerts_payload(request):
    context = {
        "project_name": settings.PROJECT_NAME,
        **build_backoffice_alerts_context(request.user),
        **_staff_ui_context(request),
    }
    return render_to_string(
        "core/partials/backoffice_alerts.html",
        context,
        request=request,
    )


def _resolve_notification_filters(data=None):
    filter_form = NotificationCenterFilterForm(data or None)
    filters = {
        "query": "",
        "severity": "",
        "history_state": "",
    }
    if filter_form.is_valid():
        filters.update(
            {
                "query": (filter_form.cleaned_data.get("query") or "").strip(),
                "severity": filter_form.cleaned_data.get("severity") or "",
                "history_state": filter_form.cleaned_data.get("history_state") or "",
            }
        )
    return filter_form, filters


def _resolve_backoffice_notifications_filters(request):
    return _resolve_notification_filters(request.GET)


def _build_backoffice_notifications_url(filters):
    params = {key: value for key, value in filters.items() if value}
    return _build_live_url("backoffice_notifications", params)


def _build_backoffice_notification_presets_context(user, filters, *, preset_form=None):
    presets = []
    for preset in BackofficeNotificationPreset.objects.filter(user=user).order_by("name", "-updated_at", "-id"):
        preset_filters = {
            "query": preset.query,
            "severity": preset.severity,
            "history_state": preset.history_state,
        }
        presets.append(
            {
                "id": preset.pk,
                "name": preset.name,
                "query": preset.query,
                "severity": preset.severity,
                "history_state": preset.history_state,
                "url": _build_backoffice_notifications_url(preset_filters),
                "is_active": all((filters.get(key, "") or "") == (preset_filters.get(key, "") or "") for key in preset_filters),
                "updated_at": preset.updated_at,
            }
        )

    return {
        "notification_presets": presets,
        "notification_preset_form": preset_form or NotificationPresetForm(),
    }


def _build_backoffice_notifications_center_view_context(request, *, filter_form=None, filters=None):
    if filter_form is None or filters is None:
        filter_form, filters = _resolve_backoffice_notifications_filters(request)
    live_query = request.GET.copy()
    live_query.pop("export", None)
    return {
        **build_backoffice_notifications_center_context(request.user, **filters),
        **_build_backoffice_notification_presets_context(request.user, filters),
        "notification_filter_form": filter_form,
        "backoffice_notifications_live_url": _build_live_url(
            "backoffice_notifications_center_live",
            live_query,
        ),
    }


def _build_backoffice_notifications_export_sections(context):
    filters = context["notification_filters"]
    return [
        {
            "title": "Фильтры",
            "headers": ["Параметр", "Значение"],
            "rows": [
                ["Поиск", filters["query"] or "Любой текст"],
                ["Срочность", filters["severity_label"] or "Любая"],
                ["Статус в истории", filters["history_state_label"] or "Все записи"],
            ],
        },
        {
            "title": "Активные сигналы",
            "headers": ["Сигнал", "Срочность", "Описание", "Отпечаток", "Действие", "Ссылка"],
            "rows": [
                [
                    alert["title"],
                    alert["severity_label"],
                    alert["description"],
                    alert["fingerprint"],
                    alert["action_label"],
                    alert["action_url"],
                ]
                for alert in context["current_alerts"]
            ],
        },
        {
            "title": "Скрытые сигналы",
            "headers": ["Сигнал", "Срочность", "Описание", "Отпечаток"],
            "rows": [
                [
                    alert["title"],
                    alert["severity_label"],
                    alert["description"],
                    alert["fingerprint"],
                ]
                for alert in context["hidden_current_alerts"]
            ],
        },
        {
            "title": "Повторные сигналы",
            "headers": ["Сигнал", "Срочность", "Описание", "Квитировано ранее"],
            "rows": [
                [
                    alert["title"],
                    alert["severity_label"],
                    alert["description"],
                    alert["ack_count"],
                ]
                for alert in context["recurrent_active_alerts"]
            ],
        },
        {
            "title": "Часто возникающие типы",
            "headers": ["Тип сигнала", "Статус", "Срочность", "Квитировано"],
            "rows": [
                [
                    alert["title"],
                    alert["status_label"],
                    alert["severity_label"],
                    alert["ack_count"],
                ]
                for alert in context["recurrent_alerts"]
            ],
        },
        {
            "title": "История квитирования",
            "headers": ["Сигнал", "Статус", "Срочность", "Отпечаток", "Квитировано", "Повторений"],
            "rows": [
                [
                    item["title"],
                    item["status_label"],
                    item["severity_label"],
                    item["fingerprint"],
                    timezone.localtime(item["acknowledged_at"]).strftime("%Y-%m-%d %H:%M"),
                    item["repeat_count"],
                ]
                for item in context["acknowledgement_history"]
            ],
        },
    ]


def _render_backoffice_notifications_center_payload(request):
    context = {
        "project_name": settings.PROJECT_NAME,
        **_build_backoffice_notifications_center_view_context(request),
        **_staff_ui_context(request),
    }
    return {
        "summary": render_to_string(
            "core/partials/backoffice_notifications_summary.html",
            context,
            request=request,
        ),
        "current": render_to_string(
            "core/partials/backoffice_notifications_current.html",
            context,
            request=request,
        ),
        "history": render_to_string(
            "core/partials/backoffice_notifications_history.html",
            context,
            request=request,
        ),
    }


def _public_order_queryset():
    return _order_print_queryset().filter(source=CustomerOrder.Source.WEBSITE)


def _public_order_lookup(raw_order_number):
    order_number = _normalize_order_number(raw_order_number)
    if not order_number:
        return None, ""
    order = _public_order_queryset().filter(order_number=order_number).first()
    if order is not None:
        _attach_order_payment_state(order)
    return order, order_number


def _encode_sse_event(event_name, payload, *, retry_ms=None):
    chunks = []
    if retry_ms is not None:
        chunks.append(f"retry: {retry_ms}")
    chunks.append(f"event: {event_name}")
    encoded_payload = json.dumps(payload, ensure_ascii=False)
    for line in encoded_payload.splitlines() or [""]:
        chunks.append(f"data: {line}")
    return "\n".join(chunks) + "\n\n"


def _stream_public_order_status_updates(raw_order_number):
    lookup_number = _normalize_order_number(raw_order_number)
    retry_ms = int(getattr(settings, "PUBLIC_ORDER_STATUS_SSE_RETRY_MS", 5000))
    interval_seconds = float(getattr(settings, "PUBLIC_ORDER_STATUS_SSE_INTERVAL_SECONDS", 5))
    max_iterations = int(getattr(settings, "PUBLIC_ORDER_STATUS_SSE_MAX_ITERATIONS", 9))
    last_signature = None

    for iteration in range(max_iterations):
        order, resolved_lookup_number = get_public_order_status_order(lookup_number)
        response_payload = _build_public_order_status_response(order, resolved_lookup_number)
        signature = json.dumps(response_payload, ensure_ascii=False, sort_keys=True)
        if signature != last_signature:
            yield _encode_sse_event(
                "order-status",
                response_payload,
                retry_ms=retry_ms if iteration == 0 else None,
            )
            last_signature = signature
        else:
            yield ": heartbeat\n\n"

        if not response_payload["ok"]:
            return
        if response_payload["order"]["final_state"]:
            return
        if iteration < max_iterations - 1:
            time.sleep(interval_seconds)


def _build_qr_svg(value):
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=2,
        image_factory=SvgPathImage,
    )
    qr.add_data(value)
    qr.make(fit=True)
    image = qr.make_image()
    buffer = BytesIO()
    image.save(buffer)
    return buffer.getvalue().decode("utf-8")


def _build_public_order_links(request, order, *, include_receipt=True):
    status_short_path = reverse("public_order_status_short", args=[order.order_number])
    links = {
        "status_short_path": status_short_path,
        "status_absolute_url": request.build_absolute_uri(status_short_path),
        "status_query_url": f"{reverse('public_order_status')}?number={order.order_number}",
    }
    links["status_qr_svg"] = _build_qr_svg(links["status_absolute_url"])
    if include_receipt:
        receipt_short_path = reverse("public_order_receipt_short", args=[order.order_number])
        links.update(
            {
                "receipt_short_path": receipt_short_path,
                "receipt_absolute_url": request.build_absolute_uri(receipt_short_path),
                "receipt_query_url": f"{reverse('public_order_receipt')}?number={order.order_number}",
            }
        )
        links["receipt_qr_svg"] = _build_qr_svg(links["receipt_absolute_url"])
    return links


def _public_order_status_lookup_url(order_number):
    return f"{reverse('public_order_status')}?number={order_number}"


def _active_kitchen_orders():
    status_priority = {
        CustomerOrder.Status.NEW: 0,
        CustomerOrder.Status.PAID: 1,
        CustomerOrder.Status.PREPARING: 2,
        CustomerOrder.Status.READY: 3,
    }
    active_orders = list(
        CustomerOrder.objects.select_related("created_by", "kitchen_actor")
        .prefetch_related(
            "items",
            Prefetch(
                "payments",
                queryset=OrderPayment.objects.select_related("processed_by").order_by("-processed_at", "-id"),
            ),
        )
        .filter(
            status__in=[
                CustomerOrder.Status.NEW,
                CustomerOrder.Status.PAID,
                CustomerOrder.Status.PREPARING,
                CustomerOrder.Status.READY,
            ]
        )
        .order_by("created_at", "id")
    )
    active_orders = _attach_orders_payment_state(active_orders)
    return sorted(
        active_orders,
        key=lambda order: (status_priority.get(order.status, 99), order.created_at, order.pk),
    )


def home(request):
    categories, menu_items = _public_menu()
    form = PublicOrderForm(request.POST or None)
    _apply_selected_quantities(menu_items, request.POST if request.method == "POST" else None)

    if request.method == "POST" and form.is_valid():
        selected_items, errors = parse_public_order_selection(request.POST, menu_items)
        if errors:
            for error in errors:
                form.add_error(None, error)
        else:
            order = create_public_order(form.cleaned_data, selected_items)
            messages.success(
                request,
                f"Фейковая оплата прошла успешно. Заказ {order.order_number} принят в работу.",
            )
            return redirect("public_order_status_short", order_number=order.order_number)

    success_order = None
    success_order_links = None
    order_number = request.GET.get("order")
    if order_number:
        success_order = _order_print_queryset().filter(order_number=order_number).first()
        if success_order is not None:
            _attach_order_payment_state(success_order)
            success_order_links = _build_public_order_links(
                request,
                success_order,
                include_receipt=success_order.latest_successful_charge is not None,
            )

    return render(
        request,
        "core/home.html",
        {
            "project_name": settings.PROJECT_NAME,
            "environment": settings.ENVIRONMENT,
            "categories": categories,
            "form": form,
            "success_order": success_order,
            "success_order_links": success_order_links,
            "roles": _roles_overview(),
            "modules": _module_overview(),
            "stop_list_items": [item for item in menu_items if item.is_on_stop_list][:6],
            **_staff_ui_context(request),
            **_dashboard_metrics(menu_items),
        },
    )


def _render_public_order_status_page(request, raw_order_number):
    order, lookup_number = _public_order_lookup(raw_order_number)
    payload = _build_order_print_payload(order) if order is not None else None
    journey = _build_public_order_journey(order) if order is not None else None
    customer_action = _build_public_order_customer_action(order) if order is not None else None
    customer_attention = _build_public_order_attention(order) if order is not None else None
    public_links = None
    if order is not None:
        public_links = _build_public_order_links(
            request,
            order,
            include_receipt=payload["latest_charge"] is not None,
        )
    return render(
        request,
        "core/public_order_status.html",
        {
            "project_name": settings.PROJECT_NAME,
            "order": order,
            "payload": payload,
            "journey": journey,
            "customer_action": customer_action,
            "customer_attention": customer_attention,
            "lookup_number": lookup_number,
            "lookup_failed": bool(lookup_number and order is None),
            "public_links": public_links,
            **_staff_ui_context(request),
        },
    )


def public_order_status(request):
    return _render_public_order_status_page(request, request.GET.get("number", ""))


def public_order_status_short(request, order_number):
    return _render_public_order_status_page(request, order_number)


def public_order_status_live(request):
    order, lookup_number = get_public_order_status_order(request.GET.get("number", ""))
    payload = _build_public_order_status_response(order, lookup_number)
    return JsonResponse(payload, status=200 if payload["ok"] else 404)


def public_order_status_stream(request):
    response = StreamingHttpResponse(
        _stream_public_order_status_updates(request.GET.get("number", "")),
        content_type="text/event-stream",
    )
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    return response


def _render_public_order_receipt_page(request, raw_order_number):
    order, lookup_number = _public_order_lookup(raw_order_number)
    payload = _build_order_print_payload(order) if order is not None else None
    if order is None or payload["latest_charge"] is None:
        return redirect(_public_order_status_lookup_url(lookup_number))

    payment = payload["latest_charge"]
    public_links = _build_public_order_links(request, order, include_receipt=True)
    return render(
        request,
        "core/public_order_receipt.html",
        {
            "project_name": settings.PROJECT_NAME,
            "order": order,
            "payment": payment,
            "payload": payload,
            "public_links": public_links,
            **_staff_ui_context(request),
        },
    )


def public_order_receipt(request):
    return _render_public_order_receipt_page(request, request.GET.get("number", ""))


def public_order_receipt_short(request, order_number):
    return _render_public_order_receipt_page(request, order_number)


@login_required
def backoffice(request):
    if not user_has_backoffice_access(request.user):
        return render(
            request,
            "403.html",
            {
                "project_name": settings.PROJECT_NAME,
                "reason": "У этой учетной записи нет назначенной рабочей роли.",
            },
            status=403,
        )

    if not user_has_any_role(request.user, OVERVIEW_ROLES):
        return redirect(get_default_backoffice_url(request.user))

    categories, menu_items = _public_menu()
    return render(
        request,
        "core/backoffice.html",
        {
            "project_name": settings.PROJECT_NAME,
            "roles": _roles_overview(),
            "modules": _module_overview(),
            "backoffice_nav": _backoffice_navigation(request.user, "overview"),
            "has_reports_access": user_has_any_role(request.user, REPORTING_ROLES),
            "recent_purchase_orders": _recent_purchase_orders(limit=5),
            "recent_stocktakes": _recent_stocktakes(limit=4),
            "recent_shift_sessions": _recent_shift_sessions(limit=4),
            "recent_shift_closures": _recent_shift_closures(limit=4),
            **_staff_ui_context(request),
            **_build_backoffice_overview_live_context(request, menu_items=menu_items),
        },
    )


@role_required(*OVERVIEW_ROLES)
def backoffice_live(request):
    if request.method != "GET":
        return JsonResponse({"ok": False, "error": "method_not_allowed"}, status=405)

    _categories, menu_items = _public_menu()
    return JsonResponse(
        {
            "ok": True,
            "fragments": _render_backoffice_overview_live_payload(request, menu_items=menu_items),
            "updated_at": timezone.localtime().isoformat(),
        }
    )


@role_required(*BACKOFFICE_ALERT_ROLES)
def backoffice_notifications_live(request):
    if request.method != "GET":
        return JsonResponse({"ok": False, "error": "method_not_allowed"}, status=405)

    return JsonResponse(
        {
            "ok": True,
            "fragment": _render_backoffice_alerts_payload(request),
            "updated_at": timezone.localtime().isoformat(),
        }
    )


@role_required(*BACKOFFICE_ALERT_ROLES)
def backoffice_notifications(request):
    filter_form, filters = _resolve_backoffice_notifications_filters(request)
    context = _build_backoffice_notifications_center_view_context(
        request,
        filter_form=filter_form,
        filters=filters,
    )
    export_format = request.GET.get("export")
    if export_format in {"csv", "xlsx"} and filter_form.is_valid():
        sections = _build_backoffice_notifications_export_sections(context)
        filename = _build_snapshot_export_filename("notifications", export_format)
        if export_format == "csv":
            return _render_tabular_csv(filename, sections)
        return _render_tabular_xlsx(filename, sections)

    return render(
        request,
        "core/backoffice_notifications.html",
        {
            "project_name": settings.PROJECT_NAME,
            "backoffice_nav": _backoffice_navigation(request.user, "notifications"),
            **_staff_ui_context(request),
            **context,
        },
    )


@role_required(*BACKOFFICE_ALERT_ROLES)
def backoffice_notifications_center_live(request):
    if request.method != "GET":
        return JsonResponse({"ok": False, "error": "method_not_allowed"}, status=405)

    return JsonResponse(
        {
            "ok": True,
            "fragments": _render_backoffice_notifications_center_payload(request),
            "updated_at": timezone.localtime().isoformat(),
        }
    )


@role_required(*BACKOFFICE_ALERT_ROLES)
def backoffice_notification_preset_save(request):
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "method_not_allowed"}, status=405)

    preset_form = NotificationPresetForm(request.POST)
    filter_form, filters = _resolve_notification_filters(request.POST)
    redirect_url = _build_backoffice_notifications_url(filters)
    if not any(filters.values()):
        messages.error(request, "Нельзя сохранить пустой пресет без выбранных фильтров.")
        return redirect(redirect_url)
    if not preset_form.is_valid():
        messages.error(request, "Не удалось сохранить пресет: укажи корректное название.")
        return redirect(redirect_url)

    preset_name = preset_form.cleaned_data["name"].strip()
    preset, created = BackofficeNotificationPreset.objects.update_or_create(
        user=request.user,
        name=preset_name,
        defaults=filters,
    )
    if created:
        messages.success(request, f"Пресет '{preset.name}' сохранен.")
    else:
        messages.success(request, f"Пресет '{preset.name}' обновлен под текущую выборку.")
    return redirect(redirect_url)


@role_required(*BACKOFFICE_ALERT_ROLES)
def backoffice_notification_preset_delete(request, preset_id):
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "method_not_allowed"}, status=405)

    _filter_form, filters = _resolve_notification_filters(request.POST)
    redirect_url = _build_backoffice_notifications_url(filters)
    preset = get_object_or_404(
        BackofficeNotificationPreset,
        pk=preset_id,
        user=request.user,
    )
    preset_name = preset.name
    preset.delete()
    messages.success(request, f"Пресет '{preset_name}' удален.")
    return redirect(redirect_url)


@role_required(*BACKOFFICE_ALERT_ROLES)
def backoffice_notifications_acknowledge_filtered(request):
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "method_not_allowed"}, status=405)

    _filter_form, filters = _resolve_notification_filters(request.POST)
    redirect_url = _build_backoffice_notifications_url(filters)
    current_alerts = build_backoffice_notifications_center_context(
        request.user,
        **filters,
    )["current_alerts"]
    if not current_alerts:
        messages.success(request, "По текущему фильтру нет активных сигналов для скрытия.")
        return redirect(redirect_url)

    BackofficeAlertAcknowledgement.objects.bulk_create(
        [
            BackofficeAlertAcknowledgement(
                user=request.user,
                alert_key=alert["key"],
                fingerprint=alert["fingerprint"],
            )
            for alert in current_alerts
        ],
        ignore_conflicts=True,
    )
    messages.success(
        request,
        f"Скрыто сигналов по текущей выборке: {len(current_alerts)}.",
    )
    return redirect(redirect_url)


@role_required(*BACKOFFICE_ALERT_ROLES)
def backoffice_notification_acknowledge(request):
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "method_not_allowed"}, status=405)

    alert_key = request.POST.get("alert_key", "").strip()
    fingerprint = request.POST.get("fingerprint", "").strip()
    current_alerts = build_backoffice_alerts_context(
        request.user,
        include_acknowledged=True,
    )["backoffice_alerts"]
    if not any(
        alert["key"] == alert_key and alert["fingerprint"] == fingerprint for alert in current_alerts
    ):
        return JsonResponse({"ok": False, "error": "alert_not_found"}, status=404)

    BackofficeAlertAcknowledgement.objects.get_or_create(
        user=request.user,
        alert_key=alert_key,
        fingerprint=fingerprint,
    )
    return JsonResponse(
        {
            "ok": True,
            "fragment": _render_backoffice_alerts_payload(request),
            "updated_at": timezone.localtime().isoformat(),
        }
    )


@role_required(*REPORTING_ROLES)
def backoffice_reports(request):
    _categories, menu_items = _public_menu()
    reports_context = _build_backoffice_reports_live_context(request, menu_items=menu_items)
    export_format = request.GET.get("export")
    if export_format in {"csv", "xlsx"}:
        sections = _build_report_export_sections(
            reports_context["date_from"],
            reports_context["date_to"],
            reports_context,
            reports_context["report_filter_summary"],
        )
        filename = _build_report_export_filename(
            reports_context["date_from"],
            reports_context["date_to"],
            source=reports_context["selected_source"],
            payment_method=reports_context["selected_payment_method"],
            payment_scope=reports_context["selected_payment_scope"],
            extension=export_format,
        )
        if export_format == "csv":
            return _render_report_csv(filename, sections)
        return _render_report_xlsx(filename, sections)

    return render(
        request,
        "core/backoffice_reports.html",
        {
            "project_name": settings.PROJECT_NAME,
            "backoffice_nav": _backoffice_navigation(request.user, "reports"),
            **_staff_ui_context(request),
            **reports_context,
        },
    )


@role_required(*REPORTING_ROLES)
def backoffice_reports_live(request):
    if request.method != "GET":
        return JsonResponse({"ok": False, "error": "method_not_allowed"}, status=405)

    _categories, menu_items = _public_menu()
    return JsonResponse(
        {
            "ok": True,
            "fragments": _render_backoffice_reports_live_payload(request, menu_items=menu_items),
            "updated_at": timezone.localtime().isoformat(),
        }
    )


@role_required(*SHIFT_OPEN_ROLES)
def backoffice_shift_open(request):
    _categories, menu_items = _public_menu()
    staff_queryset = _staff_queryset()
    active_shifts = list(_active_shift_sessions())
    active_shift_queryset = _active_shift_sessions()
    active_shift_summary = _build_shift_open_summary(active_shifts)
    export_format = request.GET.get("export")
    if request.method == "GET" and export_format in {"csv", "xlsx"}:
        sections = _build_shift_open_export_sections(active_shifts, active_shift_summary)
        filename = _build_snapshot_export_filename("shift-open", export_format)
        if export_format == "csv":
            return _render_tabular_csv(filename, sections)
        return _render_tabular_xlsx(filename, sections)

    action = request.POST.get("shift_action")
    form = ShiftOpenForm(
        request.POST if action == "open_shift" else None,
        staff_queryset=staff_queryset,
        initial_opened_by=request.user,
    )
    cash_operation_form = ShiftCashOperationForm(
        request.POST if action == "cash_operation" else None,
        shift_queryset=active_shift_queryset,
    )

    if request.method == "POST" and action == "open_shift" and form.is_valid():
        try:
            shift_session = _open_shift_session(
                started_at=form.cleaned_data["started_at"],
                opening_cash_amount=form.cleaned_data["opening_cash_amount"],
                assigned_staff=list(form.cleaned_data["assigned_staff"]),
                comment=form.cleaned_data.get("comment", ""),
                actor=request.user,
            )
        except ValidationError as exc:
            for error in exc.messages:
                form.add_error(None, error)
        else:
            messages.success(request, f"Смена {shift_session.number} открыта.")
            return redirect(f"{reverse('backoffice_shift_open')}?shift={shift_session.number}")
    elif request.method == "POST" and action == "cash_operation" and cash_operation_form.is_valid():
        operation = _create_shift_cash_operation(
            shift_session=cash_operation_form.cleaned_data["shift_session"],
            operation_type=cash_operation_form.cleaned_data["operation_type"],
            amount=cash_operation_form.cleaned_data["amount"],
            note=cash_operation_form.cleaned_data.get("note", ""),
            actor=request.user,
        )
        messages.success(
            request,
            (
                f"Кассовая операция '{operation.get_operation_type_display()}' "
                f"на сумму {operation.amount} ₽ сохранена."
            ),
        )
        return redirect(f"{reverse('backoffice_shift_open')}?shift={operation.shift_session.number}")

    return render(
        request,
        "core/backoffice_shift_open.html",
        {
            "project_name": settings.PROJECT_NAME,
            "backoffice_nav": _backoffice_navigation(request.user, "shift_open"),
            "form": form,
            "cash_operation_form": cash_operation_form,
            "export_csv_url": _build_export_url(request, "csv"),
            "export_xlsx_url": _build_export_url(request, "xlsx"),
            **_staff_ui_context(request),
            **_build_backoffice_shift_open_live_context(request, menu_items=menu_items),
        },
    )


@role_required(*SHIFT_OPEN_ROLES)
def backoffice_shift_open_live(request):
    if request.method != "GET":
        return JsonResponse({"ok": False, "error": "method_not_allowed"}, status=405)

    _categories, menu_items = _public_menu()
    return JsonResponse(
        {
            "ok": True,
            "fragments": _render_backoffice_shift_open_live_payload(request, menu_items=menu_items),
            "updated_at": timezone.localtime().isoformat(),
        }
    )


@role_required(*SHIFT_CLOSE_ROLES)
def backoffice_shift_close(request):
    _categories, menu_items = _public_menu()
    preview_query_keys = {"shift_session", "closed_at", "stocktake_session", "actual_cash_amount"}
    data = (
        request.POST
        if request.method == "POST"
        else (request.GET if any(key in request.GET for key in preview_query_keys) else None)
    )
    shift_close_state = _resolve_shift_close_state(request, data=data)
    form = shift_close_state["form"]
    selected_shift = shift_close_state["selected_shift"]
    preview_started_at = shift_close_state["preview_started_at"]
    preview_closed_at = shift_close_state["preview_closed_at"]
    selected_stocktake = shift_close_state["selected_stocktake"]
    preview_snapshot = shift_close_state["preview_snapshot"]
    active_shift_sessions = shift_close_state["active_shift_sessions"]
    export_format = request.GET.get("export")
    if request.method == "GET" and export_format in {"csv", "xlsx"}:
        sections = _build_shift_close_export_sections(
            active_shift_sessions,
            selected_shift,
            preview_started_at,
            preview_closed_at,
            selected_stocktake,
            preview_snapshot,
        )
        filename = _build_snapshot_export_filename("shift-close", export_format)
        if export_format == "csv":
            return _render_tabular_csv(filename, sections)
        return _render_tabular_xlsx(filename, sections)

    if request.method == "POST" and form.is_valid() and selected_shift is not None:
        closure = _create_shift_closure(
            shift_session=form.cleaned_data["shift_session"],
            closed_at=form.cleaned_data["closed_at"],
            stocktake_session=form.cleaned_data["stocktake_session"],
            actual_cash_amount=form.cleaned_data["actual_cash_amount"],
            comment=form.cleaned_data.get("comment", ""),
            actor=request.user,
        )
        messages.success(request, f"Смена {closure.number} закрыта и snapshot сохранен.")
        return redirect(f"{reverse('backoffice_shift_close')}?closure={closure.number}")

    return render(
        request,
        "core/backoffice_shift_close.html",
        {
            "project_name": settings.PROJECT_NAME,
            "backoffice_nav": _backoffice_navigation(request.user, "shift_close"),
            "form": form,
            "export_csv_url": _build_export_url(request, "csv"),
            "export_xlsx_url": _build_export_url(request, "xlsx"),
            **_staff_ui_context(request),
            **_build_backoffice_shift_close_live_context(request, menu_items=menu_items),
        },
    )


@role_required(*SHIFT_CLOSE_ROLES)
def backoffice_shift_close_live(request):
    if request.method != "GET":
        return JsonResponse({"ok": False, "error": "method_not_allowed"}, status=405)

    _categories, menu_items = _public_menu()
    return JsonResponse(
        {
            "ok": True,
            "fragments": _render_backoffice_shift_close_live_payload(request, menu_items=menu_items),
            "updated_at": timezone.localtime().isoformat(),
        }
    )


@role_required(*SHIFT_CLOSE_ROLES)
def backoffice_shift_close_print(request, closure_id):
    closure = get_object_or_404(
        ShiftClosure.objects.select_related("shift_session", "opened_by", "closed_by", "stocktake_session"),
        pk=closure_id,
    )
    return render(
        request,
        "core/backoffice_shift_close_print.html",
        {
            "project_name": settings.PROJECT_NAME,
            "closure": closure,
            **_staff_ui_context(request),
        },
    )


@role_required(*STOCKTAKE_ROLES)
def backoffice_stocktake(request):
    _categories, menu_items = _public_menu()
    ingredients = list(
        Ingredient.objects.filter(is_active=True).prefetch_related("batches").order_by("name")
    )
    form = StocktakeForm(request.POST or None, ingredients=ingredients)
    (
        report_filter_form,
        date_from,
        date_to,
        _selected_source,
        _selected_payment_method,
        _selected_payment_scope,
    ) = _resolve_report_period(request)
    stocktake_report = _build_stocktake_reports(date_from, date_to)
    export_format = request.GET.get("export")
    if request.method == "GET" and export_format in {"csv", "xlsx"}:
        sections = _build_stocktake_export_sections(date_from, date_to, stocktake_report)
        filename = _build_period_export_filename("stocktake", date_from, date_to, export_format)
        if export_format == "csv":
            return _render_tabular_csv(filename, sections)
        return _render_tabular_xlsx(filename, sections)

    if request.method == "POST" and form.is_valid():
        session = complete_stocktake(
            form.cleaned_data.get("comment", ""),
            form.get_counted_items(),
            actor=request.user,
            is_shift_close=form.cleaned_data.get("is_shift_close", False),
        )
        messages.success(
            request,
            f"Инвентаризация {session.number} проведена и остатки пересчитаны.",
        )
        return redirect(f"{reverse('backoffice_stocktake')}?session={session.number}")

    return render(
        request,
        "core/backoffice_stocktake.html",
        {
            "project_name": settings.PROJECT_NAME,
            "backoffice_nav": _backoffice_navigation(request.user, "stocktake"),
            "form": form,
            "count_rows": form.get_count_rows(),
            "report_filter_form": report_filter_form,
            "date_from": date_from,
            "date_to": date_to,
            "export_csv_url": _build_export_url(request, "csv"),
            "export_xlsx_url": _build_export_url(request, "xlsx"),
            **_staff_ui_context(request),
            **_build_backoffice_stocktake_live_context(request, menu_items=menu_items),
        },
    )


@role_required(*STOCKTAKE_ROLES)
def backoffice_stocktake_live(request):
    if request.method != "GET":
        return JsonResponse({"ok": False, "error": "method_not_allowed"}, status=405)

    _categories, menu_items = _public_menu()
    return JsonResponse(
        {
            "ok": True,
            "fragments": _render_backoffice_stocktake_live_payload(request, menu_items=menu_items),
            "updated_at": timezone.localtime().isoformat(),
        }
    )


@role_required(*PROCUREMENT_ROLES)
def backoffice_procurement(request):
    _categories, menu_items = _public_menu()
    all_ingredients = list(
        Ingredient.objects.filter(is_active=True)
        .select_related("preferred_supplier")
        .prefetch_related("batches")
        .order_by("name")
    )
    selected_supplier = _resolve_procurement_supplier(request)
    ingredients = all_ingredients
    if selected_supplier is not None:
        ingredients = [
            ingredient
            for ingredient in all_ingredients
            if ingredient.preferred_supplier_id == selected_supplier.pk
        ]

    action = request.POST.get("procurement_action") if request.method == "POST" else ""
    supplier_form = SupplierForm(
        request.POST if action == "create_supplier" else None,
        prefix="supplier",
    )
    purchase_order_form = PurchaseOrderForm(
        request.POST if action == "create_order" else None,
        ingredients=ingredients,
        selected_supplier=selected_supplier,
        prefix="purchase",
    )

    if request.method == "POST":
        if action == "create_supplier" and supplier_form.is_valid():
            supplier = create_supplier(supplier_form.cleaned_data, actor=request.user)
            messages.success(request, f"Поставщик '{supplier.name}' добавлен.")
            return redirect(f"{reverse('backoffice_procurement')}?supplier={supplier.pk}")

        if action == "create_order" and purchase_order_form.is_valid():
            purchase_order = create_purchase_order(
                purchase_order_form.cleaned_data,
                purchase_order_form.get_selected_items(),
                actor=request.user,
            )
            messages.success(
                request,
                f"Заказ поставщику {purchase_order.number} сформирован.",
            )
            return redirect(
                f"{reverse('backoffice_procurement')}?po={purchase_order.number}&supplier={purchase_order.supplier_id}"
            )

        if action == "receive_order":
            purchase_order = get_object_or_404(PurchaseOrder, pk=request.POST.get("purchase_order_id"))
            try:
                created_batches = receive_purchase_order(purchase_order, actor=request.user)
            except ValidationError as exc:
                error_message = exc.messages[0] if exc.messages else "Не удалось принять поставку."
                messages.error(request, error_message)
            else:
                messages.success(
                    request,
                    (
                        f"Заказ {purchase_order.number} принят на склад. "
                        f"Создано партий: {len(created_batches)}."
                    ),
                )
            return redirect(f"{reverse('backoffice_procurement')}?supplier={purchase_order.supplier_id}")

    export_format = request.GET.get("export")
    if request.method == "GET" and export_format in {"csv", "xlsx"}:
        sections = _build_procurement_export_sections(
            all_ingredients,
            selected_supplier,
            *_build_procurement_supplier_snapshots(all_ingredients),
        )
        filename = _build_snapshot_export_filename("procurement", export_format)
        if export_format == "csv":
            return _render_tabular_csv(filename, sections)
        return _render_tabular_xlsx(filename, sections)

    return render(
        request,
        "core/backoffice_procurement.html",
        {
            "project_name": settings.PROJECT_NAME,
            "backoffice_nav": _backoffice_navigation(request.user, "procurement"),
            "supplier_form": supplier_form,
            "purchase_order_form": purchase_order_form,
            "purchase_order_rows": purchase_order_form.get_ingredient_rows(),
            "export_csv_url": _build_export_url(request, "csv"),
            "export_xlsx_url": _build_export_url(request, "xlsx"),
            **_staff_ui_context(request),
            **_build_backoffice_procurement_live_context(request, menu_items=menu_items),
        },
    )


@role_required(*PROCUREMENT_ROLES)
def backoffice_procurement_live(request):
    if request.method != "GET":
        return JsonResponse({"ok": False, "error": "method_not_allowed"}, status=405)

    _categories, menu_items = _public_menu()
    return JsonResponse(
        {
            "ok": True,
            "fragments": _render_backoffice_procurement_live_payload(request, menu_items=menu_items),
            "updated_at": timezone.localtime().isoformat(),
        }
    )


@role_required(*MENU_ROLES)
def backoffice_menu(request):
    categories, menu_items = _menu_catalog()
    ingredients = list(
        Ingredient.objects.select_related("preferred_supplier")
        .prefetch_related("batches")
        .order_by("name")
    )
    export_format = request.GET.get("export")
    if request.method == "GET" and export_format in {"csv", "xlsx"}:
        sections = _build_menu_export_sections(categories, menu_items, ingredients)
        filename = _build_snapshot_export_filename("menu-catalog", export_format)
        if export_format == "csv":
            return _render_tabular_csv(filename, sections)
        return _render_tabular_xlsx(filename, sections)

    action = request.POST.get("menu_action") if request.method == "POST" else ""
    (
        selected_category,
        selected_menu_item,
        selected_ingredient,
        selected_recipe_item,
    ) = _resolve_menu_management_selection(request)
    (
        category_form,
        ingredient_form,
        menu_item_form,
        recipe_item_form,
    ) = _build_menu_management_forms(
        request=request,
        action=action,
        selected_category=selected_category,
        selected_menu_item=selected_menu_item,
        selected_ingredient=selected_ingredient,
        selected_recipe_item=selected_recipe_item,
    )
    selected_category_state = _category_lifecycle_state(selected_category)
    selected_menu_item_state = _menu_item_lifecycle_state(selected_menu_item)
    selected_ingredient_state = _ingredient_lifecycle_state(selected_ingredient)

    if request.method == "POST":
        if action == "save_category" and category_form.is_valid():
            is_create = category_form.instance.pk is None
            category = category_form.save()
            messages.success(
                request,
                (
                    f"Категория '{category.name}' добавлена."
                    if is_create
                    else f"Категория '{category.name}' обновлена."
                ),
            )
            return redirect(_menu_management_url(category=category))

        if action == "archive_category":
            category = _selected_object(MenuCategory.objects.all(), request.POST.get("category_id"))
            if category is None:
                messages.error(request, "Категория не найдена.")
                return redirect("backoffice_menu")
            _archive_category(category, actor=request.user)
            messages.success(request, f"Категория '{category.name}' архивирована.")
            return redirect(_menu_management_url(category=category))

        if action == "restore_category":
            category = _selected_object(MenuCategory.objects.all(), request.POST.get("category_id"))
            if category is None:
                messages.error(request, "Категория не найдена.")
                return redirect("backoffice_menu")
            _restore_category(category, actor=request.user)
            messages.success(request, f"Категория '{category.name}' восстановлена.")
            return redirect(_menu_management_url(category=category))

        if action == "delete_category":
            category = _selected_object(MenuCategory.objects.all(), request.POST.get("category_id"))
            if category is None:
                messages.error(request, "Категория не найдена.")
                return redirect("backoffice_menu")
            category_state = _category_lifecycle_state(category)
            if not category_state["can_delete"]:
                messages.error(
                    request,
                    (
                        f"Нельзя удалить категорию '{category.name}', пока с ней связаны "
                        f"{_format_blockers_text(category_state['blockers'])}."
                    ),
                )
                return redirect(_menu_management_url(category=category))
            _delete_category(category, actor=request.user)
            messages.success(request, f"Категория '{category.name}' удалена.")
            return redirect("backoffice_menu")

        if action == "save_ingredient" and ingredient_form.is_valid():
            is_create = ingredient_form.instance.pk is None
            ingredient = ingredient_form.save()
            messages.success(
                request,
                (
                    f"Ингредиент '{ingredient.name}' добавлен."
                    if is_create
                    else f"Ингредиент '{ingredient.name}' обновлен."
                ),
            )
            return redirect(_menu_management_url(ingredient=ingredient))

        if action == "archive_ingredient":
            ingredient = _selected_object(
                Ingredient.objects.select_related("preferred_supplier").prefetch_related("batches"),
                request.POST.get("ingredient_id"),
            )
            if ingredient is None:
                messages.error(request, "Ингредиент не найден.")
                return redirect("backoffice_menu")
            _archive_ingredient(ingredient, actor=request.user)
            messages.success(request, f"Ингредиент '{ingredient.name}' архивирован.")
            return redirect(_menu_management_url(ingredient=ingredient))

        if action == "restore_ingredient":
            ingredient = _selected_object(
                Ingredient.objects.select_related("preferred_supplier").prefetch_related("batches"),
                request.POST.get("ingredient_id"),
            )
            if ingredient is None:
                messages.error(request, "Ингредиент не найден.")
                return redirect("backoffice_menu")
            _restore_ingredient(ingredient, actor=request.user)
            messages.success(request, f"Ингредиент '{ingredient.name}' восстановлен.")
            return redirect(_menu_management_url(ingredient=ingredient))

        if action == "delete_ingredient":
            ingredient = _selected_object(
                Ingredient.objects.select_related("preferred_supplier").prefetch_related("batches"),
                request.POST.get("ingredient_id"),
            )
            if ingredient is None:
                messages.error(request, "Ингредиент не найден.")
                return redirect("backoffice_menu")
            ingredient_state = _ingredient_lifecycle_state(ingredient)
            if not ingredient_state["can_delete"]:
                messages.error(
                    request,
                    (
                        f"Нельзя удалить ингредиент '{ingredient.name}', пока с ним связаны "
                        f"{_format_blockers_text(ingredient_state['blockers'])}."
                    ),
                )
                return redirect(_menu_management_url(ingredient=ingredient))
            _delete_ingredient(ingredient, actor=request.user)
            messages.success(request, f"Ингредиент '{ingredient.name}' удален.")
            return redirect("backoffice_menu")

        if action == "save_menu_item" and menu_item_form.is_valid():
            is_create = menu_item_form.instance.pk is None
            menu_item = menu_item_form.save()
            messages.success(
                request,
                (
                    f"Позиция '{menu_item.name}' добавлена в меню."
                    if is_create
                    else f"Позиция '{menu_item.name}' обновлена."
                ),
            )
            return redirect(_menu_management_url(category=menu_item.category, item=menu_item))

        if action == "archive_menu_item":
            menu_item = _selected_object(
                MenuItem.objects.select_related("category"),
                request.POST.get("item_id"),
            )
            if menu_item is None:
                messages.error(request, "Позиция меню не найдена.")
                return redirect("backoffice_menu")
            _archive_menu_item(menu_item, actor=request.user)
            messages.success(request, f"Позиция '{menu_item.name}' снята с публикации.")
            return redirect(_menu_management_url(category=menu_item.category, item=menu_item))

        if action == "restore_menu_item":
            menu_item = _selected_object(
                MenuItem.objects.select_related("category"),
                request.POST.get("item_id"),
            )
            if menu_item is None:
                messages.error(request, "Позиция меню не найдена.")
                return redirect("backoffice_menu")
            _restore_menu_item(menu_item, actor=request.user)
            messages.success(request, f"Позиция '{menu_item.name}' опубликована снова.")
            return redirect(_menu_management_url(category=menu_item.category, item=menu_item))

        if action == "delete_menu_item":
            menu_item = _selected_object(
                MenuItem.objects.select_related("category"),
                request.POST.get("item_id"),
            )
            if menu_item is None:
                messages.error(request, "Позиция меню не найдена.")
                return redirect("backoffice_menu")
            menu_item_state = _menu_item_lifecycle_state(menu_item)
            if not menu_item_state["can_delete"]:
                messages.error(
                    request,
                    (
                        f"Нельзя удалить позицию '{menu_item.name}', пока с ней связаны "
                        f"{_format_blockers_text(menu_item_state['blockers'])}."
                    ),
                )
                return redirect(_menu_management_url(category=menu_item.category, item=menu_item))
            category = menu_item.category
            menu_item_name = menu_item.name
            _delete_menu_item(menu_item, actor=request.user)
            messages.success(request, f"Позиция '{menu_item_name}' удалена.")
            return redirect(_menu_management_url(category=category))

        if action == "save_recipe_item" and recipe_item_form.is_valid():
            is_create = recipe_item_form.instance.pk is None
            recipe_item = recipe_item_form.save()
            messages.success(
                request,
                (
                    f"Строка техкарты для '{recipe_item.menu_item.name}' добавлена."
                    if is_create
                    else f"Строка техкарты для '{recipe_item.menu_item.name}' обновлена."
                ),
            )
            return redirect(
                _menu_management_url(
                    category=recipe_item.menu_item.category,
                    item=recipe_item.menu_item,
                    ingredient=recipe_item.ingredient,
                    recipe=recipe_item,
                )
            )

        if action == "delete_recipe_item":
            recipe_item = _selected_object(
                RecipeItem.objects.select_related("menu_item__category", "ingredient"),
                request.POST.get("recipe_id"),
            )
            if recipe_item is None:
                messages.error(request, "Строка техкарты не найдена.")
                return redirect("backoffice_menu")

            menu_item = recipe_item.menu_item
            category = menu_item.category
            ingredient = recipe_item.ingredient
            recipe_item.delete()
            messages.success(
                request,
                f"Ингредиент '{ingredient.name}' удален из техкарты позиции '{menu_item.name}'.",
            )
            return redirect(_menu_management_url(category=category, item=menu_item))

    if selected_menu_item is not None:
        selected_menu_item.recipe_card = selected_menu_item._recipe_items_list()

    return render(
        request,
        "core/backoffice_menu.html",
        {
            "project_name": settings.PROJECT_NAME,
            "backoffice_nav": _backoffice_navigation(request.user, "menu"),
            "categories": categories,
            "ingredients": ingredients,
            "category_form": category_form,
            "ingredient_form": ingredient_form,
            "menu_item_form": menu_item_form,
            "recipe_item_form": recipe_item_form,
            "selected_category": selected_category,
            "selected_menu_item": selected_menu_item,
            "selected_ingredient": selected_ingredient,
            "selected_recipe_item": selected_recipe_item,
            "selected_category_state": selected_category_state,
            "selected_menu_item_state": selected_menu_item_state,
            "selected_ingredient_state": selected_ingredient_state,
            **_staff_ui_context(request),
            **_menu_catalog_metrics(categories, menu_items),
        },
    )


@role_required(*INVENTORY_ROLES)
def backoffice_inventory(request):
    _categories, menu_items = _public_menu()
    export_format = request.GET.get("export")
    if request.method == "GET" and export_format in {"csv", "xlsx"}:
        ingredients = list(
            Ingredient.objects.select_related("preferred_supplier")
            .prefetch_related("batches")
            .order_by("name")
        )
        stop_list_items = [item for item in menu_items if item.is_on_stop_list]
        sections = _build_inventory_export_sections(ingredients, stop_list_items)
        filename = _build_snapshot_export_filename("inventory-snapshot", export_format)
        if export_format == "csv":
            return _render_tabular_csv(filename, sections)
        return _render_tabular_xlsx(filename, sections)

    action = request.POST.get("inventory_action") if request.method == "POST" else ""
    receipt_form = StockReceiptForm(
        request.POST if action == "receipt" else None,
        prefix="receipt",
    )
    writeoff_form = StockWriteOffForm(
        request.POST if action == "writeoff" else None,
        prefix="writeoff",
    )

    if request.method == "POST":
        if action == "receipt" and receipt_form.is_valid():
            batch = receipt_form.save()
            record_stock_receipt(batch, actor=request.user)
            messages.success(
                request,
                (
                    f"Партия {batch.batch_code or 'без кода'} для ингредиента "
                    f"'{batch.ingredient.name}' оприходована."
                ),
            )
            return redirect("backoffice_inventory")

        if action == "writeoff" and writeoff_form.is_valid():
            ingredient = writeoff_form.cleaned_data["ingredient"]
            quantity = writeoff_form.cleaned_data["quantity"]
            reason = writeoff_form.cleaned_data["reason"]
            note = writeoff_form.cleaned_data["note"]
            try:
                movements = write_off_ingredient(
                    ingredient,
                    quantity,
                    reason,
                    actor=request.user,
                    note=note,
                )
            except ValidationError as exc:
                for error in exc.messages:
                    writeoff_form.add_error(None, error)
            else:
                messages.success(
                    request,
                    (
                        f"Списано {sum((movement.quantity for movement in movements), Decimal('0.00'))} "
                        f"{ingredient.get_unit_display()} ингредиента '{ingredient.name}'."
                    ),
                )
                return redirect("backoffice_inventory")

    return render(
        request,
        "core/backoffice_inventory.html",
        {
            "project_name": settings.PROJECT_NAME,
            "backoffice_nav": _backoffice_navigation(request.user, "inventory"),
            "receipt_form": receipt_form,
            "writeoff_form": writeoff_form,
            **_staff_ui_context(request),
            **_build_backoffice_inventory_live_context(menu_items=menu_items),
        },
    )


@role_required(*INVENTORY_ROLES)
def backoffice_inventory_live(request):
    if request.method != "GET":
        return JsonResponse({"ok": False, "error": "method_not_allowed"}, status=405)

    _categories, menu_items = _public_menu()
    return JsonResponse(
        {
            "ok": True,
            "fragments": _render_backoffice_inventory_live_payload(request, menu_items=menu_items),
            "updated_at": timezone.localtime().isoformat(),
        }
    )


@role_required(*ORDER_DESK_ROLES)
def backoffice_order_create(request):
    categories, menu_items = _public_menu()
    export_format = request.GET.get("export")
    if request.method == "GET" and export_format in {"csv", "xlsx"}:
        sections = _build_order_create_export_sections(categories, menu_items)
        filename = _build_snapshot_export_filename("order-desk", export_format)
        if export_format == "csv":
            return _render_tabular_csv(filename, sections)
        return _render_tabular_xlsx(filename, sections)

    form = BackofficeOrderForm(request.POST or None)
    _apply_selected_quantities(menu_items, request.POST if request.method == "POST" else None)

    if request.method == "POST" and form.is_valid():
        selected_items, errors = parse_order_selection(request.POST, menu_items)
        if errors:
            for error in errors:
                form.add_error(None, error)
        else:
            order = create_backoffice_order(form.cleaned_data, selected_items, actor=request.user)
            messages.success(
                request,
                f"Внутренний заказ {order.order_number} создан и передан в смену.",
            )
            return redirect(f"{reverse('backoffice_order_create')}?order={order.order_number}")

    return render(
        request,
        "core/backoffice_order_create.html",
        {
            "project_name": settings.PROJECT_NAME,
            "backoffice_nav": _backoffice_navigation(request.user, "orders"),
            "categories": categories,
            "form": form,
            "export_csv_url": _build_export_url(request, "csv"),
            "export_xlsx_url": _build_export_url(request, "xlsx"),
            **_staff_ui_context(request),
            **_build_backoffice_order_create_live_context(request, menu_items=menu_items),
        },
    )


@role_required(*ORDER_DESK_ROLES)
def backoffice_order_create_live(request):
    if request.method != "GET":
        return JsonResponse({"ok": False, "error": "method_not_allowed"}, status=405)

    _categories, menu_items = _public_menu()
    return JsonResponse(
        {
            "ok": True,
            "fragments": _render_backoffice_order_create_live_payload(request, menu_items=menu_items),
            "updated_at": timezone.localtime().isoformat(),
        }
    )


@role_required(*(ORDER_DESK_ROLES | KITCHEN_ROLES))
def backoffice_order_payment(request, order_id):
    fallback_url = reverse("backoffice_order_create")
    raw_next_url = request.POST.get("next", "").strip()
    next_url = raw_next_url if raw_next_url.startswith("/") else fallback_url
    if request.method != "POST":
        return redirect(next_url)

    order = get_object_or_404(
        CustomerOrder.objects.select_related("created_by", "kitchen_actor"),
        pk=order_id,
    )
    if order.source != CustomerOrder.Source.BACKOFFICE:
        messages.error(request, "Оплату через backoffice можно фиксировать только для внутренних заказов.")
        return redirect(next_url)

    form = BackofficeOrderPaymentForm(request.POST)
    if not form.is_valid():
        error_message = next(iter(form.errors.values()))[0] if form.errors else "Не удалось обработать оплату."
        messages.error(request, error_message)
        return redirect(next_url)

    try:
        payment = process_order_payment(
            order,
            payment_method=form.cleaned_data["payment_method"],
            amount=form.cleaned_data.get("amount"),
            outcome=form.cleaned_data["outcome"],
            actor=request.user,
            external_reference=form.cleaned_data.get("external_reference", ""),
            note=form.cleaned_data.get("note", ""),
        )
    except ValidationError as exc:
        error_message = exc.messages[0] if exc.messages else "Не удалось обработать оплату."
        messages.error(request, error_message)
        return redirect(next_url)

    if payment.is_successful:
        order = _order_print_queryset().get(pk=order.pk)
        _attach_order_payment_state(order)
        messages.success(
            request,
            (
                f"Оплата {payment.number} на {payment.amount} ₽ по заказу {order.order_number} проведена. "
                f"Канал: {_payment_provider_label(payment.provider_code)}."
            )
            if order.remaining_payment_amount <= Decimal("0.00")
            else (
                f"Платеж {payment.number} на {payment.amount} ₽ принят. "
                f"Внесено {order.net_paid_total} ₽, осталось {order.remaining_payment_amount} ₽."
            ),
        )
    else:
        messages.error(
            request,
            (
                f"По заказу {order.order_number} зафиксирована попытка оплаты "
                f"{payment.number} на {payment.amount} ₽: {payment.get_status_display().lower()}."
            ),
        )
    return redirect(next_url)


@role_required(*ORDER_DESK_ROLES)
def backoffice_order_cancel(request, order_id):
    fallback_url = reverse("backoffice_order_create")
    raw_next_url = request.POST.get("next", "").strip()
    next_url = raw_next_url if raw_next_url.startswith("/") else fallback_url
    if request.method != "POST":
        return redirect(next_url)

    order = get_object_or_404(
        CustomerOrder.objects.select_related("created_by", "kitchen_actor").prefetch_related("payments"),
        pk=order_id,
    )

    try:
        order, restored_movements, refund = cancel_order(order, actor=request.user)
    except ValidationError as exc:
        error_message = exc.messages[0] if exc.messages else "Не удалось отменить заказ."
        messages.error(request, error_message)
        return redirect(next_url)

    restored_quantity = sum((movement.quantity for movement in restored_movements), Decimal("0.00")).quantize(
        Decimal("0.01")
    )
    if refund is not None:
        messages.success(
            request,
            (
                f"Заказ {order.order_number} отменен, ингредиенты возвращены на склад "
                f"({restored_quantity}) и оформлен возврат {refund.number}."
            ),
        )
    else:
        messages.success(
            request,
            (
                f"Заказ {order.order_number} отменен, ингредиенты возвращены на склад "
                f"({restored_quantity})."
            ),
    )
    return redirect(next_url)


@role_required(*ORDER_DESK_ROLES)
def backoffice_order_item_cancel(request, item_id):
    fallback_url = reverse("backoffice_order_create")
    raw_next_url = request.POST.get("next", "").strip()
    next_url = raw_next_url if raw_next_url.startswith("/") else fallback_url
    if request.method != "POST":
        return redirect(next_url)

    order_item = get_object_or_404(
        CustomerOrderItem.objects.select_related("order__created_by", "order__kitchen_actor"),
        pk=item_id,
    )
    form = BackofficeOrderItemCancelForm(request.POST)
    if not form.is_valid():
        error_message = next(iter(form.errors.values()))[0] if form.errors else "Не удалось отменить позицию."
        messages.error(request, error_message)
        return redirect(next_url)

    try:
        order, item, restored_movements, refund = cancel_order_item(
            order_item,
            quantity=form.cleaned_data["quantity"],
            actor=request.user,
            note=form.cleaned_data.get("note", ""),
        )
    except ValidationError as exc:
        error_message = exc.messages[0] if exc.messages else "Не удалось отменить позицию."
        messages.error(request, error_message)
        return redirect(next_url)

    restored_quantity = sum((movement.quantity for movement in restored_movements), Decimal("0.00")).quantize(
        Decimal("0.01")
    )
    if refund is not None:
        messages.success(
            request,
            (
                f"Позиция '{item.menu_item_name}' скорректирована: отменено {form.cleaned_data['quantity']} ед., "
                f"на склад возвращено {restored_quantity}, возврат {refund.number} оформлен."
            ),
        )
    else:
        messages.success(
            request,
            (
                f"Позиция '{item.menu_item_name}' скорректирована: отменено {form.cleaned_data['quantity']} ед., "
                f"на склад возвращено {restored_quantity}."
            ),
        )
    return redirect(next_url)


@role_required(*ORDER_DESK_ROLES)
def backoffice_order_refund(request, order_id):
    fallback_url = reverse("backoffice_order_create")
    raw_next_url = request.POST.get("next", "").strip()
    next_url = raw_next_url if raw_next_url.startswith("/") else fallback_url
    if request.method != "POST":
        return redirect(next_url)

    order = get_object_or_404(
        CustomerOrder.objects.select_related("created_by", "kitchen_actor").prefetch_related("payments"),
        pk=order_id,
    )
    if order.source != CustomerOrder.Source.BACKOFFICE:
        messages.error(request, "Возврат через backoffice можно оформить только для внутренних заказов.")
        return redirect(next_url)

    form = BackofficeOrderRefundForm(request.POST)
    if not form.is_valid():
        error_message = next(iter(form.errors.values()))[0] if form.errors else "Не удалось оформить возврат."
        messages.error(request, error_message)
        return redirect(next_url)

    try:
        refund = refund_order(
            order,
            actor=request.user,
            external_reference=form.cleaned_data.get("external_reference", ""),
            note=form.cleaned_data.get("note", ""),
        )
    except ValidationError as exc:
        error_message = exc.messages[0] if exc.messages else "Не удалось оформить возврат."
        messages.error(request, error_message)
        return redirect(next_url)

    messages.success(
        request,
        (
            f"Возврат {refund.number} по заказу {order.order_number} оформлен. "
            f"Канал: {_payment_provider_label(refund.provider_code)}."
        ),
    )
    return redirect(next_url)


@role_required(*ORDER_DESK_ROLES)
def backoffice_order_item_refund(request, item_id):
    fallback_url = reverse("backoffice_order_create")
    raw_next_url = request.POST.get("next", "").strip()
    next_url = raw_next_url if raw_next_url.startswith("/") else fallback_url
    if request.method != "POST":
        return redirect(next_url)

    order_item = get_object_or_404(
        CustomerOrderItem.objects.select_related("order__created_by", "order__kitchen_actor"),
        pk=item_id,
    )
    form = BackofficeOrderItemRefundForm(request.POST)
    if not form.is_valid():
        error_message = next(iter(form.errors.values()))[0] if form.errors else "Не удалось оформить возврат по позиции."
        messages.error(request, error_message)
        return redirect(next_url)

    try:
        order, item, refund = refund_order_item(
            order_item,
            quantity=form.cleaned_data["quantity"],
            actor=request.user,
            external_reference=form.cleaned_data.get("external_reference", ""),
            note=form.cleaned_data.get("note", ""),
        )
    except ValidationError as exc:
        error_message = exc.messages[0] if exc.messages else "Не удалось оформить возврат по позиции."
        messages.error(request, error_message)
        return redirect(next_url)

    messages.success(
        request,
        (
            f"По позиции '{item.menu_item_name}' оформлен возврат {refund.number} "
            f"на {refund.amount} ₽."
        ),
    )
    return redirect(next_url)


@role_required(*(ORDER_DESK_ROLES | KITCHEN_ROLES))
def backoffice_payment_receipt(request, payment_id):
    payment = get_object_or_404(
        OrderPayment.objects.select_related(
            "order__created_by__employee_profile",
            "order__kitchen_actor__employee_profile",
            "processed_by__employee_profile",
        ).prefetch_related("order__items__menu_item__category"),
        pk=payment_id,
    )
    order = payment.order
    _attach_order_payment_state(order)
    payload = {
        "provider_label": _payment_provider_label(payment.provider_code),
        "is_refund": payment.is_refund,
        "signed_amount": payment.signed_amount,
        "created_by_display": _staff_display_name(order.created_by),
        "kitchen_actor_display": _staff_display_name(order.kitchen_actor),
        "items_count": order.items.count(),
        "total_quantity": sum((item.quantity for item in order.items.all()), 0),
        "successful_charges_total": order.successful_charges_total,
        "successful_refunds_total": order.successful_refunds_total,
        "net_paid_total": order.net_paid_total,
        "remaining_payment_amount": order.remaining_payment_amount,
        "has_split_payment": order.has_split_payment,
        "can_view_order_print": user_has_any_role(request.user, ORDER_DESK_ROLES),
    }
    return render(
        request,
        "core/backoffice_payment_receipt.html",
        {
            "project_name": settings.PROJECT_NAME,
            "payment": payment,
            "order": order,
            "payload": payload,
            "kitchen_ticket_url": reverse("backoffice_kitchen_ticket", args=[order.pk]),
            **_staff_ui_context(request),
        },
    )


@role_required(*ORDER_DESK_ROLES)
def backoffice_order_print(request, order_id):
    order = get_object_or_404(_order_print_queryset(), pk=order_id)
    payload = _build_order_print_payload(order)
    return render(
        request,
        "core/backoffice_order_print.html",
        {
            "project_name": settings.PROJECT_NAME,
            "order": order,
            "payload": payload,
            "kitchen_ticket_url": reverse("backoffice_kitchen_ticket", args=[order.pk]),
            **_staff_ui_context(request),
        },
    )


@role_required(*(ORDER_DESK_ROLES | KITCHEN_ROLES))
def backoffice_kitchen_ticket(request, order_id):
    order = get_object_or_404(_order_print_queryset(), pk=order_id)
    payload = _build_order_print_payload(order)
    return render(
        request,
        "core/backoffice_kitchen_ticket.html",
        {
            "project_name": settings.PROJECT_NAME,
            "order": order,
            "payload": payload,
            "can_view_order_print": user_has_any_role(request.user, ORDER_DESK_ROLES),
            **_staff_ui_context(request),
        },
    )


@role_required(*KITCHEN_ROLES)
def backoffice_kitchen(request):
    _categories, menu_items = _public_menu()
    kitchen_live_context = _build_backoffice_kitchen_live_context(menu_items=menu_items)
    active_orders = kitchen_live_context["active_orders"]
    completed_orders = kitchen_live_context["completed_orders"]
    export_format = request.GET.get("export")
    if request.method == "GET" and export_format in {"csv", "xlsx"}:
        sections = _build_kitchen_export_sections(active_orders, completed_orders)
        filename = _build_snapshot_export_filename("kitchen", export_format)
        if export_format == "csv":
            return _render_tabular_csv(filename, sections)
        return _render_tabular_xlsx(filename, sections)

    return render(
        request,
        "core/backoffice_kitchen.html",
        {
            "project_name": settings.PROJECT_NAME,
            "backoffice_nav": _backoffice_navigation(request.user, "kitchen"),
            "export_csv_url": _build_export_url(request, "csv"),
            "export_xlsx_url": _build_export_url(request, "xlsx"),
            **_staff_ui_context(request),
            **kitchen_live_context,
        },
    )


@role_required(*KITCHEN_ROLES)
def backoffice_kitchen_live(request):
    if request.method != "GET":
        return JsonResponse({"ok": False, "error": "method_not_allowed"}, status=405)

    _categories, menu_items = _public_menu()
    return JsonResponse(
        {
            "ok": True,
            "fragments": _render_backoffice_kitchen_live_payload(request, menu_items=menu_items),
            "updated_at": timezone.localtime().isoformat(),
        }
    )


@role_required(*KITCHEN_ROLES)
def backoffice_order_status(request, order_id):
    if request.method != "POST":
        return redirect("backoffice_kitchen")

    order = get_object_or_404(CustomerOrder, pk=order_id)
    next_status = request.POST.get("status", "")

    try:
        transition_order_status(
            order,
            next_status,
            actor=request.user,
            payment_method=request.POST.get("payment_method") or None,
        )
    except ValidationError as exc:
        error_message = exc.messages[0] if exc.messages else "Не удалось изменить статус заказа."
        messages.error(request, error_message)
    else:
        messages.success(
            request,
            f"Заказ {order.order_number} переведен в статус '{order.get_status_display()}'.",
        )

    return redirect("backoffice_kitchen")


def frontend_test(request):
    return render(
        request,
        "core/frontend_test.html",
        {
            "project_name": settings.PROJECT_NAME,
            "environment": settings.ENVIRONMENT,
        },
    )


def health(request):
    return JsonResponse(build_liveness_report())


def ready(request):
    payload = build_readiness_report()
    return JsonResponse(payload, status=200 if payload["ok"] else 503)
