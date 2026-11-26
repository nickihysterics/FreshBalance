from apps.core.backoffice_alerts import build_backoffice_alerts_context
from apps.staff.access import user_has_backoffice_access


def backoffice_alerts(request):
    if not getattr(request.user, "is_authenticated", False):
        return {}
    if not request.path.startswith("/backoffice/"):
        return {}
    if not user_has_backoffice_access(request.user):
        return {}
    return build_backoffice_alerts_context(request.user)
