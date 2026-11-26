from django.urls import path

from apps.staff.views import StaffLoginView, staff_logout

urlpatterns = [
    path("login/", StaffLoginView.as_view(), name="staff_login"),
    path("logout/", staff_logout, name="staff_logout"),
]
