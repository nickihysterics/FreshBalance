from decimal import Decimal
from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone

from apps.menu.models import MenuItem

ZERO = Decimal("0.00")


class CustomerOrder(models.Model):
    class Status(models.TextChoices):
        NEW = "new", "Новый"
        PAID = "paid", "Оплачен"
        PREPARING = "preparing", "Готовится"
        READY = "ready", "Готов"
        COMPLETED = "completed", "Выдан"
        CANCELLED = "cancelled", "Отменен"

    class PaymentStatus(models.TextChoices):
        PENDING = "pending", "Ожидает оплаты"
        PAID = "paid", "Оплачен"
        REFUNDED = "refunded", "Возврат"

    class PaymentMethod(models.TextChoices):
        CASH = "cash", "Наличные"
        CARD = "card", "Карта"
        SBP = "sbp", "СБП"
        ONLINE = "online", "Онлайн"
        MIXED = "mixed", "Смешанная"

    class Source(models.TextChoices):
        WEBSITE = "website", "Публичная страница"
        BACKOFFICE = "backoffice", "Внутренний интерфейс"

    order_number = models.CharField(max_length=32, unique=True, editable=False, verbose_name="Номер")
    customer_name = models.CharField(max_length=120, verbose_name="Имя клиента")
    phone = models.CharField(max_length=32, verbose_name="Телефон")
    comment = models.TextField(blank=True, verbose_name="Комментарий")
    source = models.CharField(
        max_length=16,
        choices=Source.choices,
        default=Source.WEBSITE,
        verbose_name="Источник",
    )
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.NEW,
        verbose_name="Статус",
    )
    payment_status = models.CharField(
        max_length=16,
        choices=PaymentStatus.choices,
        default=PaymentStatus.PENDING,
        verbose_name="Оплата",
    )
    payment_method = models.CharField(
        max_length=16,
        choices=PaymentMethod.choices,
        blank=True,
        verbose_name="Способ оплаты",
    )
    total_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=ZERO,
        validators=[MinValueValidator(ZERO)],
        verbose_name="Сумма",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_customer_orders",
        verbose_name="Создал заказ",
    )
    kitchen_actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="kitchen_customer_orders",
        verbose_name="Последний сотрудник кухни",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Создан")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Обновлен")
    paid_at = models.DateTimeField(null=True, blank=True, verbose_name="Оплачен")
    refunded_at = models.DateTimeField(null=True, blank=True, verbose_name="Возвращен")

    class Meta:
        verbose_name = "Заказ"
        verbose_name_plural = "Заказы"
        ordering = ["-created_at"]

    def __str__(self):
        return self.order_number

    def save(self, *args, **kwargs):
        if not self.order_number:
            timestamp = timezone.localtime().strftime("%y%m%d")
            self.order_number = f"FB-{timestamp}-{uuid4().hex[:6].upper()}"
        super().save(*args, **kwargs)

    def recalculate_totals(self, save=True):
        total = sum((item.line_total for item in self.items.all()), ZERO)
        self.total_amount = total.quantize(Decimal("0.01"))
        if save:
            self.save(update_fields=["total_amount", "updated_at"])
        return self.total_amount

    def mark_as_paid(self, payment_method=None, save=True):
        if self.status == self.Status.NEW:
            self.status = self.Status.PAID
        self.payment_status = self.PaymentStatus.PAID
        if payment_method:
            self.payment_method = payment_method
        elif not self.payment_method and self.source == self.Source.WEBSITE:
            self.payment_method = self.PaymentMethod.ONLINE
        self.paid_at = timezone.now()
        self.refunded_at = None
        if save:
            self.save(
                update_fields=[
                    "status",
                    "payment_status",
                    "payment_method",
                    "paid_at",
                    "refunded_at",
                    "updated_at",
                ]
            )

    def mark_as_refunded(self, save=True):
        if self.status in {
            self.Status.NEW,
            self.Status.PAID,
            self.Status.PREPARING,
            self.Status.READY,
        }:
            self.status = self.Status.CANCELLED
        self.payment_status = self.PaymentStatus.REFUNDED
        self.refunded_at = timezone.now()
        if save:
            self.save(update_fields=["status", "payment_status", "refunded_at", "updated_at"])


class OrderPayment(models.Model):
    class OperationType(models.TextChoices):
        CHARGE = "charge", "Оплата"
        REFUND = "refund", "Возврат"

    class Status(models.TextChoices):
        CAPTURED = "captured", "Успешно"
        DECLINED = "declined", "Отклонено"
        ERROR = "error", "Ошибка"

    number = models.CharField(max_length=32, unique=True, editable=False, verbose_name="Номер операции")
    order = models.ForeignKey(
        CustomerOrder,
        on_delete=models.CASCADE,
        related_name="payments",
        verbose_name="Заказ",
    )
    payment_method = models.CharField(
        max_length=16,
        choices=CustomerOrder.PaymentMethod.choices,
        verbose_name="Способ оплаты",
    )
    operation_type = models.CharField(
        max_length=16,
        choices=OperationType.choices,
        default=OperationType.CHARGE,
        verbose_name="Тип операции",
    )
    amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=ZERO,
        validators=[MinValueValidator(ZERO)],
        verbose_name="Сумма",
    )
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.CAPTURED,
        verbose_name="Результат",
    )
    provider_code = models.CharField(max_length=24, blank=True, verbose_name="Канал оплаты")
    external_reference = models.CharField(max_length=64, blank=True, verbose_name="Внешняя ссылка/чек")
    note = models.TextField(blank=True, verbose_name="Комментарий")
    processed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="order_payments",
        verbose_name="Провел",
    )
    processed_at = models.DateTimeField(default=timezone.now, verbose_name="Проведен")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Создан")

    class Meta:
        verbose_name = "Платеж по заказу"
        verbose_name_plural = "Платежи по заказам"
        ordering = ["-processed_at", "-id"]

    def __str__(self):
        return f"{self.number} • {self.order.order_number}"

    def save(self, *args, **kwargs):
        if not self.number:
            timestamp = timezone.localtime().strftime("%y%m%d")
            prefix = "RFD" if self.operation_type == self.OperationType.REFUND else "PAY"
            self.number = f"{prefix}-{timestamp}-{uuid4().hex[:6].upper()}"
        super().save(*args, **kwargs)

    @property
    def is_successful(self):
        return self.status == self.Status.CAPTURED

    @property
    def is_charge(self):
        return self.operation_type == self.OperationType.CHARGE

    @property
    def is_refund(self):
        return self.operation_type == self.OperationType.REFUND

    @property
    def signed_amount(self):
        if self.is_refund:
            return -self.amount
        return self.amount


class CustomerOrderItem(models.Model):
    order = models.ForeignKey(
        CustomerOrder,
        on_delete=models.CASCADE,
        related_name="items",
        verbose_name="Заказ",
    )
    menu_item = models.ForeignKey(
        MenuItem,
        on_delete=models.PROTECT,
        related_name="order_items",
        verbose_name="Позиция меню",
    )
    menu_item_name = models.CharField(max_length=140, verbose_name="Название позиции")
    quantity = models.PositiveIntegerField(verbose_name="Количество")
    cancelled_quantity = models.PositiveIntegerField(default=0, verbose_name="Отменено")
    refunded_quantity = models.PositiveIntegerField(default=0, verbose_name="Возвращено")
    unit_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(ZERO)],
        verbose_name="Цена за единицу",
    )
    line_total = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=ZERO,
        validators=[MinValueValidator(ZERO)],
        verbose_name="Сумма",
    )

    class Meta:
        verbose_name = "Строка заказа"
        verbose_name_plural = "Строки заказа"

    def __str__(self):
        return f"{self.menu_item_name} x {self.quantity}"

    @property
    def active_quantity(self):
        return max(self.quantity - self.cancelled_quantity - self.refunded_quantity, 0)

    @property
    def current_quantity(self):
        return self.active_quantity

    @property
    def original_line_total(self):
        return (self.unit_price * self.quantity).quantize(Decimal("0.01"))

    @property
    def has_adjustments(self):
        return bool(self.cancelled_quantity or self.refunded_quantity)

    @property
    def adjustment_summary(self):
        parts = []
        if self.cancelled_quantity:
            parts.append(f"отменено {self.cancelled_quantity}")
        if self.refunded_quantity:
            parts.append(f"возврат {self.refunded_quantity}")
        return " • ".join(parts)

    def save(self, *args, **kwargs):
        if not self.menu_item_name:
            self.menu_item_name = self.menu_item.name
        if self.cancelled_quantity + self.refunded_quantity > self.quantity:
            raise ValidationError("Сумма отмененных и возвращенных единиц не может превышать количество позиции.")
        active_quantity = self.active_quantity
        self.line_total = (self.unit_price * active_quantity).quantize(Decimal("0.01"))
        super().save(*args, **kwargs)
