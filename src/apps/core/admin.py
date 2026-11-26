from django.conf import settings
from django.contrib import admin

from apps.core.models import ActionLog, ShiftCashOperation, ShiftClosure, ShiftSession
from apps.staff.admin_mixins import ManagementAdminMixin

admin.site.site_header = f"{settings.PROJECT_NAME} Admin"
admin.site.site_title = settings.PROJECT_NAME
admin.site.index_title = "Управление фитнес-кафе"


@admin.register(ActionLog)
class ActionLogAdmin(ManagementAdminMixin, admin.ModelAdmin):
    list_display = (
        "created_at",
        "action_type",
        "actor_name",
        "actor_role",
        "target_repr",
    )
    list_filter = ("action_type", "actor_role", "created_at")
    readonly_fields = (
        "created_at",
        "action_type",
        "actor",
        "actor_name",
        "actor_role",
        "target_type",
        "target_id",
        "target_repr",
        "description",
        "metadata",
    )
    search_fields = ("actor_name", "target_repr", "description")
    add_roles = set()
    change_roles = set()
    delete_roles = set()
    audit_enabled = False


@admin.register(ShiftClosure)
class ShiftClosureAdmin(ManagementAdminMixin, admin.ModelAdmin):
    list_display = (
        "number",
        "shift_session",
        "started_at",
        "closed_at",
        "opened_by_name",
        "closed_by",
        "revenue_total",
        "orders_count",
        "stocktake_session",
    )
    list_filter = ("closed_at", "closed_by")
    list_select_related = ("shift_session", "opened_by", "closed_by", "stocktake_session")
    readonly_fields = (
        "number",
        "shift_session",
        "opened_by",
        "opened_by_name",
        "opened_by_role",
        "closed_by",
        "closed_by_name",
        "closed_by_role",
        "started_at",
        "closed_at",
        "stocktake_session",
        "comment",
        "opening_cash_amount",
        "expected_cash_amount",
        "actual_cash_amount",
        "cash_variance_amount",
        "orders_count",
        "paid_orders_count",
        "pending_payment_orders_count",
        "refunded_orders_count",
        "completed_orders_count",
        "cancelled_orders_count",
        "revenue_total",
        "average_check",
        "writeoff_events_count",
        "stocktake_discrepancy_lines_count",
        "top_menu_item_name",
        "top_menu_item_quantity",
        "source_summary",
        "payment_summary",
        "payment_method_summary",
        "cash_operation_summary",
        "cash_sales_total",
        "cashless_sales_total",
        "cash_refunds_total",
        "cash_operations_total",
        "assigned_staff_summary",
        "desk_staff_summary",
        "kitchen_staff_summary",
        "created_at",
    )
    search_fields = (
        "number",
        "comment",
        "opened_by__username",
        "closed_by__username",
        "opened_by_name",
        "closed_by_name",
        "top_menu_item_name",
    )
    add_roles = set()
    change_roles = set()
    delete_roles = set()
    audit_enabled = False


@admin.register(ShiftSession)
class ShiftSessionAdmin(ManagementAdminMixin, admin.ModelAdmin):
    list_display = (
        "number",
        "status",
        "started_at",
        "closed_at",
        "opened_by_name",
        "opening_cash_amount",
    )
    list_filter = ("status", "started_at", "closed_at")
    list_select_related = ("opened_by",)
    readonly_fields = (
        "number",
        "status",
        "opened_by",
        "opened_by_name",
        "opened_by_role",
        "assigned_staff_summary",
        "started_at",
        "closed_at",
        "opening_cash_amount",
        "comment",
        "created_at",
    )
    filter_horizontal = ("assigned_staff",)
    search_fields = ("number", "opened_by_name", "comment")
    add_roles = set()
    change_roles = set()
    delete_roles = set()
    audit_enabled = False


@admin.register(ShiftCashOperation)
class ShiftCashOperationAdmin(ManagementAdminMixin, admin.ModelAdmin):
    list_display = (
        "shift_session",
        "operation_type",
        "amount",
        "created_by",
        "created_at",
    )
    list_filter = ("operation_type", "created_at")
    list_select_related = ("shift_session", "created_by")
    readonly_fields = ("shift_session", "operation_type", "amount", "note", "created_by", "created_at")
    search_fields = ("shift_session__number", "note", "created_by__username")
    add_roles = set()
    change_roles = set()
    delete_roles = set()
    audit_enabled = False
