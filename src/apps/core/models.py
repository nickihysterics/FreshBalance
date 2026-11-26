from uuid import uuid4

from django.conf import settings
from django.db import models
from django.utils import timezone


class ActionLog(models.Model):
    class ActionType(models.TextChoices):
        SHIFT_OPENED = "shift_opened", "Открытие смены"
        CASH_OPERATION_CREATED = "cash_operation_created", "Кассовая операция"
        STOCK_RECEIPT = "stock_receipt", "Приход партии"
        STOCK_WRITEOFF = "stock_writeoff", "Списание"
        STOCKTAKE_COMPLETED = "stocktake_completed", "Инвентаризация"
        SHIFT_CLOSED = "shift_closed", "Закрытие смены"
        SUPPLIER_CREATED = "supplier_created", "Создание поставщика"
        PURCHASE_ORDER_CREATED = "purchase_order_created", "Создание заказа поставщику"
        PURCHASE_ORDER_RECEIVED = "purchase_order_received", "Приемка заказа поставщику"
        ORDER_CREATED = "order_created", "Создание заказа"
        ORDER_PAYMENT_CAPTURED = "order_payment_captured", "Успешная оплата заказа"
        ORDER_PAYMENT_FAILED = "order_payment_failed", "Неуспешная оплата заказа"
        ORDER_REFUND_CAPTURED = "order_refund_captured", "Успешный возврат заказа"
        ORDER_CANCELLED = "order_cancelled", "Отмена заказа"
        ORDER_ITEM_CANCELLED = "order_item_cancelled", "Частичная отмена позиции заказа"
        ORDER_ITEM_REFUNDED = "order_item_refunded", "Частичный возврат позиции заказа"
        ORDER_STATUS_CHANGED = "order_status_changed", "Изменение статуса заказа"
        CATALOG_ARCHIVED = "catalog_archived", "Архивация справочника"
        CATALOG_RESTORED = "catalog_restored", "Восстановление справочника"
        CATALOG_DELETED = "catalog_deleted", "Удаление из справочника"
        ADMIN_CREATE = "admin_create", "Создание через admin"
        ADMIN_UPDATE = "admin_update", "Изменение через admin"
        ADMIN_DELETE = "admin_delete", "Удаление через admin"

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="action_logs",
        verbose_name="Сотрудник",
    )
    actor_name = models.CharField(max_length=150, blank=True, verbose_name="Имя сотрудника")
    actor_role = models.CharField(max_length=120, blank=True, verbose_name="Роль")
    action_type = models.CharField(
        max_length=32,
        choices=ActionType.choices,
        verbose_name="Тип действия",
    )
    target_type = models.CharField(max_length=120, blank=True, verbose_name="Тип объекта")
    target_id = models.PositiveIntegerField(null=True, blank=True, verbose_name="ID объекта")
    target_repr = models.CharField(max_length=255, blank=True, verbose_name="Объект")
    description = models.TextField(verbose_name="Описание")
    metadata = models.JSONField(default=dict, blank=True, verbose_name="Метаданные")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Создано")

    class Meta:
        verbose_name = "Журнал действий"
        verbose_name_plural = "Журнал действий"
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.get_action_type_display()} • {self.target_repr or self.target_type}"


class BackofficeAlertAcknowledgement(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="backoffice_alert_acknowledgements",
        verbose_name="Сотрудник",
    )
    alert_key = models.CharField(max_length=64, verbose_name="Ключ уведомления")
    fingerprint = models.CharField(max_length=255, verbose_name="Отпечаток состояния")
    acknowledged_at = models.DateTimeField(auto_now_add=True, verbose_name="Подтверждено")

    class Meta:
        verbose_name = "Квитирование backoffice-уведомления"
        verbose_name_plural = "Квитирования backoffice-уведомлений"
        ordering = ["-acknowledged_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "alert_key", "fingerprint"],
                name="unique_backoffice_alert_acknowledgement",
            )
        ]

    def __str__(self):
        return f"{self.user_id} • {self.alert_key} • {self.fingerprint}"


class BackofficeNotificationPreset(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="backoffice_notification_presets",
        verbose_name="Сотрудник",
    )
    name = models.CharField(max_length=80, verbose_name="Название")
    query = models.CharField(max_length=120, blank=True, verbose_name="Поиск")
    severity = models.CharField(max_length=16, blank=True, verbose_name="Срочность")
    history_state = models.CharField(max_length=16, blank=True, verbose_name="Статус в истории")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Создан")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Обновлен")

    class Meta:
        verbose_name = "Пресет центра уведомлений"
        verbose_name_plural = "Пресеты центра уведомлений"
        ordering = ["name", "-updated_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "name"],
                name="unique_backoffice_notification_preset",
            )
        ]

    def __str__(self):
        return f"{self.user_id} • {self.name}"


class ShiftSession(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "Открыта"
        CLOSED = "closed", "Закрыта"

    number = models.CharField(max_length=32, unique=True, editable=False, verbose_name="Номер")
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.OPEN,
        verbose_name="Статус",
    )
    opened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="opened_shift_sessions",
        verbose_name="Открыл смену",
    )
    opened_by_name = models.CharField(max_length=150, blank=True, verbose_name="Имя открывшего смену")
    opened_by_role = models.CharField(max_length=120, blank=True, verbose_name="Роль открывшего смену")
    assigned_staff = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name="assigned_shift_sessions",
        verbose_name="Состав смены",
    )
    assigned_staff_summary = models.JSONField(default=list, blank=True, verbose_name="Состав смены snapshot")
    started_at = models.DateTimeField(verbose_name="Начало смены")
    closed_at = models.DateTimeField(null=True, blank=True, verbose_name="Закрыта")
    opening_cash_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default="0.00",
        verbose_name="Стартовый остаток кассы",
    )
    comment = models.TextField(blank=True, verbose_name="Комментарий")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Создана")

    class Meta:
        verbose_name = "Открытие смены"
        verbose_name_plural = "Открытия смен"
        ordering = ["-started_at", "-id"]

    def __str__(self):
        return self.number

    def save(self, *args, **kwargs):
        if not self.number:
            timestamp = timezone.localtime().strftime("%y%m%d")
            self.number = f"SHF-{timestamp}-{uuid4().hex[:6].upper()}"
        super().save(*args, **kwargs)


class ShiftCashOperation(models.Model):
    class OperationType(models.TextChoices):
        CASH_IN = "cash_in", "Внесение в кассу"
        CASH_OUT = "cash_out", "Изъятие из кассы"
        EXPENSE = "expense", "Хозяйственный расход"

    shift_session = models.ForeignKey(
        "core.ShiftSession",
        on_delete=models.CASCADE,
        related_name="cash_operations",
        verbose_name="Смена",
    )
    operation_type = models.CharField(
        max_length=16,
        choices=OperationType.choices,
        verbose_name="Тип операции",
    )
    amount = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Сумма")
    note = models.TextField(blank=True, verbose_name="Комментарий")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="shift_cash_operations",
        verbose_name="Создал",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Создана")

    class Meta:
        verbose_name = "Кассовая операция смены"
        verbose_name_plural = "Кассовые операции смены"
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.shift_session.number} • {self.get_operation_type_display()} • {self.amount}"


class ShiftClosure(models.Model):
    number = models.CharField(max_length=32, unique=True, editable=False, verbose_name="Номер")
    shift_session = models.OneToOneField(
        "core.ShiftSession",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="shift_closure",
        verbose_name="Открытая смена",
    )
    opened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="opened_shift_closures",
        verbose_name="Открыл смену",
    )
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="shift_closures",
        verbose_name="Закрыл смену",
    )
    opened_by_name = models.CharField(max_length=150, blank=True, verbose_name="Имя открывшего смену")
    opened_by_role = models.CharField(max_length=120, blank=True, verbose_name="Роль открывшего смену")
    closed_by_name = models.CharField(max_length=150, blank=True, verbose_name="Имя закрывшего смену")
    closed_by_role = models.CharField(max_length=120, blank=True, verbose_name="Роль закрывшего смену")
    started_at = models.DateTimeField(verbose_name="Начало смены")
    closed_at = models.DateTimeField(verbose_name="Конец смены")
    stocktake_session = models.OneToOneField(
        "inventory.StocktakeSession",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="shift_closure",
        verbose_name="Итоговая инвентаризация",
    )
    comment = models.TextField(blank=True, verbose_name="Комментарий")
    opening_cash_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default="0.00",
        verbose_name="Стартовый остаток кассы",
    )
    expected_cash_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default="0.00",
        verbose_name="Расчетный остаток кассы",
    )
    actual_cash_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default="0.00",
        verbose_name="Фактический остаток кассы",
    )
    cash_variance_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default="0.00",
        verbose_name="Расхождение кассы",
    )
    orders_count = models.PositiveIntegerField(default=0, verbose_name="Заказов")
    paid_orders_count = models.PositiveIntegerField(default=0, verbose_name="Оплаченных заказов")
    pending_payment_orders_count = models.PositiveIntegerField(default=0, verbose_name="Неоплаченных заказов")
    refunded_orders_count = models.PositiveIntegerField(default=0, verbose_name="Возвратов")
    completed_orders_count = models.PositiveIntegerField(default=0, verbose_name="Выданных заказов")
    cancelled_orders_count = models.PositiveIntegerField(default=0, verbose_name="Отмененных заказов")
    revenue_total = models.DecimalField(max_digits=10, decimal_places=2, default="0.00", verbose_name="Выручка")
    average_check = models.DecimalField(max_digits=10, decimal_places=2, default="0.00", verbose_name="Средний чек")
    writeoff_events_count = models.PositiveIntegerField(default=0, verbose_name="Списаний")
    stocktake_discrepancy_lines_count = models.PositiveIntegerField(
        default=0,
        verbose_name="Строк с расхождениями",
    )
    top_menu_item_name = models.CharField(max_length=140, blank=True, verbose_name="Топ-позиция")
    top_menu_item_quantity = models.PositiveIntegerField(default=0, verbose_name="Количество топ-позиции")
    source_summary = models.JSONField(default=list, blank=True, verbose_name="Источники заказов")
    payment_summary = models.JSONField(default=list, blank=True, verbose_name="Статусы оплаты")
    payment_method_summary = models.JSONField(default=list, blank=True, verbose_name="Способы оплаты")
    cash_operation_summary = models.JSONField(default=list, blank=True, verbose_name="Кассовые операции")
    cash_sales_total = models.DecimalField(max_digits=10, decimal_places=2, default="0.00", verbose_name="Наличные продажи")
    cashless_sales_total = models.DecimalField(max_digits=10, decimal_places=2, default="0.00", verbose_name="Безналичные продажи")
    cash_refunds_total = models.DecimalField(max_digits=10, decimal_places=2, default="0.00", verbose_name="Возвраты наличными")
    cash_operations_total = models.DecimalField(max_digits=10, decimal_places=2, default="0.00", verbose_name="Кассовые операции delta")
    assigned_staff_summary = models.JSONField(default=list, blank=True, verbose_name="Назначенный состав смены")
    desk_staff_summary = models.JSONField(default=list, blank=True, verbose_name="Сводка по стойке")
    kitchen_staff_summary = models.JSONField(default=list, blank=True, verbose_name="Сводка по кухне")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Создан")

    class Meta:
        verbose_name = "Закрытие смены"
        verbose_name_plural = "Закрытия смен"
        ordering = ["-closed_at", "-id"]

    def __str__(self):
        return self.number

    def save(self, *args, **kwargs):
        if not self.number:
            timestamp = timezone.localtime().strftime("%y%m%d")
            self.number = f"CLS-{timestamp}-{uuid4().hex[:6].upper()}"
        super().save(*args, **kwargs)
