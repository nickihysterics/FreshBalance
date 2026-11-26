from django.contrib import admin

from apps.staff.access import MANAGEMENT_ROLES
from apps.staff.admin_mixins import RoleProtectedAdminMixin
from apps.staff.models import EmployeeProfile


@admin.register(EmployeeProfile)
class EmployeeProfileAdmin(RoleProtectedAdminMixin, admin.ModelAdmin):
    list_display = ("user", "role", "phone", "is_active", "hired_at")
    list_filter = ("role", "is_active")
    search_fields = ("user__username", "user__first_name", "user__last_name", "phone")
    view_roles = MANAGEMENT_ROLES
    add_roles = MANAGEMENT_ROLES
    change_roles = MANAGEMENT_ROLES
    delete_roles = MANAGEMENT_ROLES
