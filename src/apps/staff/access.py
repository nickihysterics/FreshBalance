from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from apps.staff.models import EmployeeProfile

MANAGEMENT_ROLES = {
    EmployeeProfile.Role.DIRECTOR,
    EmployeeProfile.Role.OPERATIONS_MANAGER,
    EmployeeProfile.Role.MANAGER,
}
REPORTING_ROLES = {
    EmployeeProfile.Role.DIRECTOR,
    EmployeeProfile.Role.OPERATIONS_MANAGER,
}
BACKOFFICE_ALERT_ROLES = {
    EmployeeProfile.Role.DIRECTOR,
    EmployeeProfile.Role.OPERATIONS_MANAGER,
    EmployeeProfile.Role.MANAGER,
    EmployeeProfile.Role.WAITER,
    EmployeeProfile.Role.BARISTA,
}
PROCUREMENT_ROLES = MANAGEMENT_ROLES
OVERVIEW_ROLES = MANAGEMENT_ROLES
MENU_ROLES = MANAGEMENT_ROLES
INVENTORY_ROLES = MANAGEMENT_ROLES
STOCKTAKE_ROLES = MANAGEMENT_ROLES
SHIFT_OPEN_ROLES = MANAGEMENT_ROLES
SHIFT_CLOSE_ROLES = MANAGEMENT_ROLES
ORDER_DESK_ROLES = MANAGEMENT_ROLES | {EmployeeProfile.Role.WAITER}
KITCHEN_ROLES = MANAGEMENT_ROLES | {EmployeeProfile.Role.BARISTA}

BACKOFFICE_SECTIONS = [
    {
        "key": "overview",
        "label": "Обзор",
        "url_name": "backoffice",
        "roles": OVERVIEW_ROLES,
    },
    {
        "key": "inventory",
        "label": "Склад",
        "url_name": "backoffice_inventory",
        "roles": INVENTORY_ROLES,
    },
    {
        "key": "notifications",
        "label": "Уведомления",
        "url_name": "backoffice_notifications",
        "roles": BACKOFFICE_ALERT_ROLES,
    },
    {
        "key": "menu",
        "label": "Меню",
        "url_name": "backoffice_menu",
        "roles": MENU_ROLES,
    },
    {
        "key": "stocktake",
        "label": "Инвентаризация",
        "url_name": "backoffice_stocktake",
        "roles": STOCKTAKE_ROLES,
    },
    {
        "key": "shift_open",
        "label": "Открытие смены",
        "url_name": "backoffice_shift_open",
        "roles": SHIFT_OPEN_ROLES,
    },
    {
        "key": "shift_close",
        "label": "Закрытие смены",
        "url_name": "backoffice_shift_close",
        "roles": SHIFT_CLOSE_ROLES,
    },
    {
        "key": "reports",
        "label": "Отчеты",
        "url_name": "backoffice_reports",
        "roles": REPORTING_ROLES,
    },
    {
        "key": "procurement",
        "label": "Закупки",
        "url_name": "backoffice_procurement",
        "roles": PROCUREMENT_ROLES,
    },
    {
        "key": "orders",
        "label": "Заказ официанта",
        "url_name": "backoffice_order_create",
        "roles": ORDER_DESK_ROLES,
    },
    {
        "key": "kitchen",
        "label": "Кухня",
        "url_name": "backoffice_kitchen",
        "roles": KITCHEN_ROLES,
    },
]

DEFAULT_SECTION_BY_ROLE = {
    EmployeeProfile.Role.DIRECTOR: "overview",
    EmployeeProfile.Role.OPERATIONS_MANAGER: "overview",
    EmployeeProfile.Role.MANAGER: "overview",
    EmployeeProfile.Role.WAITER: "orders",
    EmployeeProfile.Role.BARISTA: "kitchen",
}


def get_employee_profile(user):
    if not getattr(user, "is_authenticated", False):
        return None

    try:
        return user.employee_profile
    except EmployeeProfile.DoesNotExist:
        return None


def get_user_role(user):
    if getattr(user, "is_superuser", False):
        return "superuser"

    profile = get_employee_profile(user)
    if profile and profile.is_active:
        return profile.role
    return None


def get_role_label(user):
    if getattr(user, "is_superuser", False):
        return "Суперпользователь"

    profile = get_employee_profile(user)
    if profile and profile.is_active:
        return profile.get_role_display()
    return ""


def user_has_any_role(user, allowed_roles):
    if not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "is_superuser", False):
        return True

    profile = get_employee_profile(user)
    return bool(profile and profile.is_active and profile.role in allowed_roles)


def get_backoffice_sections_for_user(user):
    if not getattr(user, "is_authenticated", False):
        return []

    sections = []
    for section in BACKOFFICE_SECTIONS:
        if user_has_any_role(user, section["roles"]):
            sections.append(section)
    return sections


def user_has_backoffice_access(user):
    return bool(get_backoffice_sections_for_user(user))


def get_default_backoffice_route_name(user):
    if not getattr(user, "is_authenticated", False):
        return "staff_login"
    if getattr(user, "is_superuser", False):
        return "backoffice"

    role = get_user_role(user)
    preferred_key = DEFAULT_SECTION_BY_ROLE.get(role)
    for section in get_backoffice_sections_for_user(user):
        if section["key"] == preferred_key:
            return section["url_name"]

    sections = get_backoffice_sections_for_user(user)
    return sections[0]["url_name"] if sections else "home"


def get_default_backoffice_url(user):
    return reverse(get_default_backoffice_route_name(user))


def role_required(*allowed_roles, message="У вас нет доступа к этому разделу."):
    allowed_roles = set(allowed_roles)

    def decorator(view_func):
        @login_required
        @wraps(view_func)
        def wrapped_view(request, *args, **kwargs):
            if not user_has_any_role(request.user, allowed_roles):
                raise PermissionDenied(message)
            return view_func(request, *args, **kwargs)

        return wrapped_view

    return decorator
