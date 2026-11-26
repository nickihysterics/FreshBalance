from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.views import LoginView
from django.shortcuts import redirect
from django.views.decorators.http import require_POST

from apps.staff.access import get_default_backoffice_url, get_role_label, user_has_backoffice_access
from apps.staff.demo import DEMO_ACCOUNTS, DEMO_PASSWORD
from apps.staff.forms import StaffAuthenticationForm


class StaffLoginView(LoginView):
    template_name = "staff/login.html"
    form_class = StaffAuthenticationForm
    redirect_authenticated_user = True

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            return redirect(get_default_backoffice_url(request.user))
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        response = super().form_valid(form)
        if not user_has_backoffice_access(self.request.user):
            logout(self.request)
            form.add_error(None, "У вашей учетной записи нет доступа к backoffice.")
            return self.form_invalid(form)

        messages.success(
            self.request,
            f"Вход выполнен. Роль: {get_role_label(self.request.user) or 'сотрудник'}.",
        )
        return response

    def get_success_url(self):
        redirect_to = self.get_redirect_url()
        if redirect_to:
            return redirect_to
        return get_default_backoffice_url(self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["project_name"] = settings.PROJECT_NAME
        context["demo_accounts"] = [
            {
                "username": account["username"],
                "password": DEMO_PASSWORD,
                "role_label": account["role"].label,
            }
            for account in DEMO_ACCOUNTS
        ]
        return context


@require_POST
def staff_logout(request):
    logout(request)
    messages.success(request, "Сеанс сотрудника завершен.")
    return redirect("home")
