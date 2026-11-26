from django.contrib import admin

from apps.orders.models import CustomerOrder, CustomerOrderItem, OrderPayment
from apps.staff.access import KITCHEN_ROLES, ORDER_DESK_ROLES
from apps.staff.admin_mixins import ManagementAdminMixin


class CustomerOrderItemInline(admin.TabularInline):
    model = CustomerOrderItem
    extra = 0
    readonly_fields = ("menu_item_name", "quantity", "unit_price", "line_total")
    can_delete = False


class OrderPaymentInline(admin.TabularInline):
    model = OrderPayment
    extra = 0
    readonly_fields = (
        "number",
        "operation_type",
        "payment_method",
        "amount",
        "status",
        "provider_code",
        "external_reference",
        "note",
        "processed_by",
        "processed_at",
    )
    can_delete = False


@admin.register(CustomerOrder)
class CustomerOrderAdmin(ManagementAdminMixin, admin.ModelAdmin):
    list_display = (
        "order_number",
        "customer_name",
        "created_by",
        "kitchen_actor",
        "phone",
        "status",
        "payment_status",
        "payment_method",
        "total_amount",
        "created_at",
    )
    list_filter = ("status", "payment_status", "payment_method", "source", "created_at")
    search_fields = ("order_number", "customer_name", "phone")
    list_select_related = ("created_by", "kitchen_actor")
    readonly_fields = (
        "order_number",
        "created_by",
        "kitchen_actor",
        "created_at",
        "updated_at",
        "paid_at",
        "refunded_at",
        "payment_method",
        "total_amount",
    )
    inlines = [CustomerOrderItemInline, OrderPaymentInline]
    view_roles = ManagementAdminMixin.view_roles | ORDER_DESK_ROLES | KITCHEN_ROLES
    add_roles = ManagementAdminMixin.add_roles
    change_roles = ManagementAdminMixin.change_roles
    delete_roles = ManagementAdminMixin.delete_roles


@admin.register(CustomerOrderItem)
class CustomerOrderItemAdmin(ManagementAdminMixin, admin.ModelAdmin):
    list_display = ("order", "menu_item_name", "quantity", "unit_price", "line_total")
    list_select_related = ("order", "menu_item")
    search_fields = ("order__order_number", "menu_item_name")
    view_roles = ManagementAdminMixin.view_roles | ORDER_DESK_ROLES | KITCHEN_ROLES
    add_roles = set()
    change_roles = set()
    delete_roles = set()
    audit_enabled = False


@admin.register(OrderPayment)
class OrderPaymentAdmin(ManagementAdminMixin, admin.ModelAdmin):
    list_display = (
        "number",
        "order",
        "operation_type",
        "payment_method",
        "amount",
        "status",
        "provider_code",
        "processed_by",
        "processed_at",
    )
    list_filter = ("operation_type", "status", "payment_method", "provider_code", "processed_at")
    search_fields = ("number", "order__order_number", "external_reference")
    list_select_related = ("order", "processed_by")
    readonly_fields = (
        "number",
        "order",
        "operation_type",
        "payment_method",
        "amount",
        "status",
        "provider_code",
        "external_reference",
        "note",
        "processed_by",
        "processed_at",
        "created_at",
    )
    view_roles = ManagementAdminMixin.view_roles | ORDER_DESK_ROLES | KITCHEN_ROLES
    add_roles = set()
    change_roles = set()
    delete_roles = set()
