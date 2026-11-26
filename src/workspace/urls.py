from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("staff/", include("apps.staff.urls")),
    path("", include("apps.core.urls")),
]
