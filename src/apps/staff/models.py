from django.conf import settings
from django.db import models


class EmployeeProfile(models.Model):
    class Role(models.TextChoices):
        DIRECTOR = "director", "Директор"
        OPERATIONS_MANAGER = "operations_manager", "Управляющий"
        MANAGER = "manager", "Менеджер"
        BARISTA = "barista", "Бариста"
        WAITER = "waiter", "Официант"

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="employee_profile",
        verbose_name="Пользователь",
    )
    role = models.CharField(
        max_length=32,
        choices=Role.choices,
        default=Role.MANAGER,
        verbose_name="Должность",
    )
    phone = models.CharField(max_length=32, blank=True, verbose_name="Телефон")
    hired_at = models.DateField(null=True, blank=True, verbose_name="Дата найма")
    is_active = models.BooleanField(default=True, verbose_name="Активен")
    notes = models.TextField(blank=True, verbose_name="Комментарий")

    class Meta:
        verbose_name = "Профиль сотрудника"
        verbose_name_plural = "Профили сотрудников"
        ordering = ["role", "user__username"]

    def __str__(self):
        return f"{self.user.get_username()} ({self.get_role_display()})"
