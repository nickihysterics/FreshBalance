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
from apps.core.healthchecks import build_liveness_report, build_readiness_report
from apps.core.forms import (
    NotificationCenterFilterForm,
    NotificationPresetForm,
    ReportFilterForm,
    ShiftCashOperationForm,
    ShiftCloseForm,
    ShiftOpenForm,
)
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
    build_public_order_customer_action as _build_public_order_customer_action,
    build_public_order_journey as _build_public_order_journey,
    build_public_order_status_response as _build_public_order_status_response,
    get_public_order_status_order,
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
