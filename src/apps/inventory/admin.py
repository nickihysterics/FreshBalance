from django.contrib import admin

from apps.inventory.models import (
    Ingredient,
    PurchaseOrder,
    PurchaseOrderItem,
    StockBatch,
    StockMovement,
    StocktakeLine,
    StocktakeSession,
    Supplier,
)
from apps.staff.admin_mixins import ManagementAdminMixin


class StockBatchInline(admin.TabularInline):
    model = StockBatch
    extra = 0
    fields = ("batch_code", "supplier", "quantity_received", "quantity_remaining", "expires_at")


@admin.register(Ingredient)
class IngredientAdmin(ManagementAdminMixin, admin.ModelAdmin):
    list_display = (
        "name",
        "unit",
        "preferred_supplier",
        "calories_per_100_units",
        "available_quantity_display",
        "min_stock_level",
        "is_active",
    )
    list_filter = ("unit", "preferred_supplier", "is_active")
    list_select_related = ("preferred_supplier",)
    search_fields = ("name",)
    inlines = [StockBatchInline]

    @admin.display(description="Доступно")
    def available_quantity_display(self, obj):
        return f"{obj.available_quantity} {obj.get_unit_display()}"


@admin.register(StockBatch)
class StockBatchAdmin(ManagementAdminMixin, admin.ModelAdmin):
    list_display = (
        "ingredient",
        "batch_code",
        "supplier",
        "quantity_remaining",
        "expires_at",
        "is_expired",
    )
    list_filter = ("ingredient__unit", "expires_at")
    search_fields = ("ingredient__name", "batch_code", "supplier")


@admin.register(StockMovement)
class StockMovementAdmin(ManagementAdminMixin, admin.ModelAdmin):
    list_display = (
        "ingredient",
        "movement_type",
        "quantity",
        "batch",
        "order",
        "created_by",
        "created_at",
    )
    list_filter = ("movement_type", "created_at")
    list_select_related = ("ingredient", "batch", "order", "created_by")
    readonly_fields = (
        "ingredient",
        "batch",
        "order",
        "created_by",
        "movement_type",
        "quantity",
        "note",
        "created_at",
    )
    search_fields = ("ingredient__name", "batch__batch_code", "order__order_number", "note")
    add_roles = set()
    change_roles = set()
    delete_roles = set()
    audit_enabled = False


class PurchaseOrderItemInline(admin.TabularInline):
    model = PurchaseOrderItem
    extra = 0
    fields = ("ingredient", "quantity")


class StocktakeLineInline(admin.TabularInline):
    model = StocktakeLine
    extra = 0
    fields = (
        "ingredient",
        "expected_quantity",
        "actual_quantity",
        "difference_quantity_display",
        "discrepancy_reason",
        "note",
    )
    readonly_fields = (
        "ingredient",
        "expected_quantity",
        "actual_quantity",
        "difference_quantity_display",
        "discrepancy_reason",
        "note",
    )
    can_delete = False

    @admin.display(description="Разница")
    def difference_quantity_display(self, obj):
        return obj.difference_quantity


@admin.register(Supplier)
class SupplierAdmin(ManagementAdminMixin, admin.ModelAdmin):
    list_display = ("name", "contact_name", "phone", "email", "lead_time_days", "is_active")
    list_filter = ("is_active",)
    search_fields = ("name", "contact_name", "phone", "email")


@admin.register(PurchaseOrder)
class PurchaseOrderAdmin(ManagementAdminMixin, admin.ModelAdmin):
    list_display = ("number", "supplier", "status", "expected_for", "received_at", "created_by")
    list_filter = ("status", "expected_for", "received_at")
    list_select_related = ("supplier", "created_by")
    search_fields = ("number", "supplier__name", "comment")
    inlines = [PurchaseOrderItemInline]


@admin.register(StocktakeSession)
class StocktakeSessionAdmin(ManagementAdminMixin, admin.ModelAdmin):
    list_display = ("number", "status", "is_shift_close", "applied_at", "created_by", "comment")
    list_filter = ("status", "is_shift_close", "applied_at")
    list_select_related = ("created_by",)
    search_fields = ("number", "comment", "created_by__username")
    readonly_fields = ("number", "status", "is_shift_close", "comment", "applied_at", "created_at", "created_by")
    inlines = [StocktakeLineInline]
    add_roles = set()
    change_roles = set()
    delete_roles = set()
    audit_enabled = False
