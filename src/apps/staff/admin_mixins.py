from apps.core.audit import log_action
from apps.core.models import ActionLog
from apps.staff.access import MANAGEMENT_ROLES, user_has_any_role


class RoleProtectedAdminMixin:
    view_roles = set()
    add_roles = set()
    change_roles = set()
    delete_roles = set()
    audit_enabled = True

    def _has_roles(self, request, roles):
        if request.user.is_superuser:
            return True
        if not roles:
            return False
        return user_has_any_role(request.user, roles)

    def _role_sets(self):
        return [self.view_roles, self.add_roles, self.change_roles, self.delete_roles]

    def has_module_permission(self, request):
        if not request.user.is_active or not request.user.is_staff:
            return False
        return request.user.is_superuser or any(self._has_roles(request, roles) for roles in self._role_sets())

    def has_view_permission(self, request, obj=None):
        roles = self.view_roles or self.change_roles or self.add_roles
        return self._has_roles(request, roles)

    def has_add_permission(self, request):
        return self._has_roles(request, self.add_roles)

    def has_change_permission(self, request, obj=None):
        return self._has_roles(request, self.change_roles)

    def has_delete_permission(self, request, obj=None):
        return self._has_roles(request, self.delete_roles)

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if not self.audit_enabled:
            return

        action_type = ActionLog.ActionType.ADMIN_UPDATE if change else ActionLog.ActionType.ADMIN_CREATE
        action_label = "изменил" if change else "создал"
        log_action(
            action_type,
            f"Сотрудник {action_label} объект '{obj}' через Django admin.",
            actor=request.user,
            target=obj,
            metadata={
                "model": obj._meta.label,
                "change": change,
            },
        )

    def delete_model(self, request, obj):
        target_repr = str(obj)
        model_label = obj._meta.label
        target_id = obj.pk
        super().delete_model(request, obj)
        if not self.audit_enabled:
            return

        log_action(
            ActionLog.ActionType.ADMIN_DELETE,
            f"Сотрудник удалил объект '{target_repr}' через Django admin.",
            actor=request.user,
            metadata={
                "model": model_label,
                "target_id": target_id,
                "target_repr": target_repr,
            },
        )


class ManagementAdminMixin(RoleProtectedAdminMixin):
    view_roles = MANAGEMENT_ROLES
    add_roles = MANAGEMENT_ROLES
    change_roles = MANAGEMENT_ROLES
    delete_roles = MANAGEMENT_ROLES
