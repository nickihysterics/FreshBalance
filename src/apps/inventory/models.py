from decimal import Decimal
from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Sum
from django.utils import timezone

ZERO = Decimal("0.00")


class StockBatchQuerySet(models.QuerySet):
    def available(self):
        return self.filter(
            quantity_remaining__gt=0,
            expires_at__gte=timezone.localdate(),
        )

    def expired(self):
        return self.filter(
            quantity_remaining__gt=0,
            expires_at__lt=timezone.localdate(),
        )


class Ingredient(models.Model):
    class Unit(models.TextChoices):
        GRAM = "g", "г"
        MILLILITER = "ml", "мл"
        PIECE = "pc", "шт"

    name = models.CharField(max_length=120, unique=True, verbose_name="Ингредиент")
    unit = models.CharField(
        max_length=2,
        choices=Unit.choices,
        default=Unit.GRAM,
        verbose_name="Единица учета",
    )
    calories_per_100_units = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        validators=[MinValueValidator(ZERO)],
        verbose_name="Ккал на 100 единиц",
        help_text="100 г, 100 мл или 100 шт. в зависимости от выбранной единицы.",
    )
    proteins_per_100_units = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=ZERO,
        validators=[MinValueValidator(ZERO)],
        verbose_name="Белки на 100 единиц",
    )
    fats_per_100_units = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=ZERO,
        validators=[MinValueValidator(ZERO)],
        verbose_name="Жиры на 100 единиц",
    )
    carbs_per_100_units = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=ZERO,
        validators=[MinValueValidator(ZERO)],
        verbose_name="Углеводы на 100 единиц",
    )
    min_stock_level = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=ZERO,
        validators=[MinValueValidator(ZERO)],
        verbose_name="Минимальный остаток",
    )
    shelf_life_days = models.PositiveIntegerField(default=3, verbose_name="Срок хранения, дней")
    is_active = models.BooleanField(default=True, verbose_name="Активен")
    notes = models.TextField(blank=True, verbose_name="Комментарий")
    preferred_supplier = models.ForeignKey(
        "Supplier",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="preferred_ingredients",
        verbose_name="Основной поставщик",
    )

    class Meta:
        verbose_name = "Ингредиент"
        verbose_name_plural = "Ингредиенты"
        ordering = ["name"]

    def __str__(self):
        return self.name

    @property
    def available_quantity(self):
        prefetched_batches = getattr(self, "_prefetched_objects_cache", {}).get("batches")
        if prefetched_batches is not None:
            today = timezone.localdate()
            total = sum(
                (
                    batch.quantity_remaining
                    for batch in prefetched_batches
                    if batch.quantity_remaining > 0 and batch.expires_at >= today
                ),
                ZERO,
            )
            return total or ZERO

        total = self.batches.available().aggregate(total=Sum("quantity_remaining"))["total"]
        return total or ZERO

    @property
    def expired_quantity(self):
        prefetched_batches = getattr(self, "_prefetched_objects_cache", {}).get("batches")
        if prefetched_batches is not None:
            today = timezone.localdate()
            total = sum(
                (
                    batch.quantity_remaining
                    for batch in prefetched_batches
                    if batch.quantity_remaining > 0 and batch.expires_at < today
                ),
                ZERO,
            )
            return total or ZERO

        total = self.batches.expired().aggregate(total=Sum("quantity_remaining"))["total"]
        return total or ZERO

    @property
    def is_below_min_stock(self):
        return self.available_quantity <= self.min_stock_level

    def _deduct_from_queryset(self, quantity, queryset, *, stock_label="остатка"):
        remaining_to_consume = Decimal(str(quantity))
        if remaining_to_consume <= ZERO:
            return []

        batches = list(queryset.order_by("expires_at", "received_at", "id"))
        total_available = sum((batch.quantity_remaining for batch in batches), ZERO)
        if total_available < remaining_to_consume:
            raise ValidationError(
                f"Недостаточно {stock_label} по ингредиенту '{self.name}'."
            )

        deductions = []
        for batch in batches:
            if remaining_to_consume <= ZERO:
                break

            deduction = min(batch.quantity_remaining, remaining_to_consume)
            batch.quantity_remaining -= deduction
            batch.save(update_fields=["quantity_remaining"])
            remaining_to_consume -= deduction
            deductions.append((batch, deduction))
        return deductions

    def consume(self, quantity):
        return self._deduct_from_queryset(
            quantity,
            self.batches.available(),
            stock_label="остатка",
        )

    def write_off(self, quantity, *, expired_only=False):
        queryset = self.batches.expired() if expired_only else self.batches.available()
        stock_label = "просроченного остатка" if expired_only else "остатка"
        return self._deduct_from_queryset(quantity, queryset, stock_label=stock_label)


class Supplier(models.Model):
    name = models.CharField(max_length=120, unique=True, verbose_name="Поставщик")
    contact_name = models.CharField(max_length=120, blank=True, verbose_name="Контактное лицо")
    phone = models.CharField(max_length=32, blank=True, verbose_name="Телефон")
    email = models.EmailField(blank=True, verbose_name="Email")
    lead_time_days = models.PositiveIntegerField(default=1, verbose_name="Срок поставки, дней")
    is_active = models.BooleanField(default=True, verbose_name="Активен")
    notes = models.TextField(blank=True, verbose_name="Комментарий")

    class Meta:
        verbose_name = "Поставщик"
        verbose_name_plural = "Поставщики"
        ordering = ["name"]

    def __str__(self):
        return self.name


class StockBatch(models.Model):
    ingredient = models.ForeignKey(
        Ingredient,
        on_delete=models.CASCADE,
        related_name="batches",
        verbose_name="Ингредиент",
    )
    batch_code = models.CharField(max_length=64, blank=True, verbose_name="Код партии")
    supplier = models.CharField(max_length=120, blank=True, verbose_name="Поставщик")
    quantity_received = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(ZERO)],
        verbose_name="Приход",
    )
    quantity_remaining = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(ZERO)],
        verbose_name="Остаток",
    )
    received_at = models.DateTimeField(default=timezone.now, verbose_name="Дата поступления")
    expires_at = models.DateField(verbose_name="Годен до")
    notes = models.TextField(blank=True, verbose_name="Комментарий")

    objects = StockBatchQuerySet.as_manager()

    class Meta:
        verbose_name = "Партия"
        verbose_name_plural = "Партии"
        ordering = ["expires_at", "ingredient__name"]

    def __str__(self):
        return f"{self.ingredient.name} ({self.quantity_remaining} {self.ingredient.get_unit_display()})"

    @property
    def is_expired(self):
        return self.expires_at < timezone.localdate()

    def clean(self):
        super().clean()
        if (
            self.quantity_remaining is not None
            and self.quantity_received is not None
            and self.quantity_remaining > self.quantity_received
        ):
            raise ValidationError("Остаток партии не может быть больше прихода.")


class PurchaseOrder(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Ожидает поставки"
        RECEIVED = "received", "Принят на склад"
        CANCELLED = "cancelled", "Отменен"

    number = models.CharField(max_length=32, unique=True, editable=False, verbose_name="Номер")
    supplier = models.ForeignKey(
        Supplier,
        on_delete=models.PROTECT,
        related_name="purchase_orders",
        verbose_name="Поставщик",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="purchase_orders",
        verbose_name="Создал",
    )
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.PENDING,
        verbose_name="Статус",
    )
    expected_for = models.DateField(null=True, blank=True, verbose_name="Ожидаемая поставка")
    comment = models.TextField(blank=True, verbose_name="Комментарий")
    received_at = models.DateTimeField(null=True, blank=True, verbose_name="Принят на склад")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Создан")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Обновлен")

    class Meta:
        verbose_name = "Заказ поставщику"
        verbose_name_plural = "Заказы поставщикам"
        ordering = ["status", "-created_at", "-id"]

    def __str__(self):
        return self.number

    def save(self, *args, **kwargs):
        if not self.number:
            timestamp = timezone.localtime().strftime("%y%m%d")
            self.number = f"PO-{timestamp}-{uuid4().hex[:6].upper()}"
        super().save(*args, **kwargs)

    @property
    def total_quantity(self):
        prefetched_items = getattr(self, "_prefetched_objects_cache", {}).get("items")
        if prefetched_items is not None:
            return sum((item.quantity for item in prefetched_items), ZERO) or ZERO

        total = self.items.aggregate(total=Sum("quantity"))["total"]
        return total or ZERO

    @property
    def positions_count(self):
        prefetched_items = getattr(self, "_prefetched_objects_cache", {}).get("items")
        if prefetched_items is not None:
            return len(prefetched_items)
        return self.items.count()


class PurchaseOrderItem(models.Model):
    purchase_order = models.ForeignKey(
        PurchaseOrder,
        on_delete=models.CASCADE,
        related_name="items",
        verbose_name="Заказ поставщику",
    )
    ingredient = models.ForeignKey(
        Ingredient,
        on_delete=models.PROTECT,
        related_name="purchase_order_items",
        verbose_name="Ингредиент",
    )
    quantity = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
        verbose_name="Количество",
    )

    class Meta:
        verbose_name = "Строка заказа поставщику"
        verbose_name_plural = "Строки заказа поставщику"
        ordering = ["ingredient__name"]
        constraints = [
            models.UniqueConstraint(
                fields=["purchase_order", "ingredient"],
                name="unique_purchase_order_ingredient",
            )
        ]

    def __str__(self):
        return f"{self.ingredient.name} x {self.quantity}"


class StocktakeSession(models.Model):
    class Status(models.TextChoices):
        APPLIED = "applied", "Применен"

    number = models.CharField(max_length=32, unique=True, editable=False, verbose_name="Номер")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="stocktake_sessions",
        verbose_name="Создал",
    )
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.APPLIED,
        verbose_name="Статус",
    )
    is_shift_close = models.BooleanField(default=False, verbose_name="Закрытие смены")
    comment = models.TextField(blank=True, verbose_name="Комментарий")
    applied_at = models.DateTimeField(default=timezone.now, verbose_name="Применен")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Создан")

    class Meta:
        verbose_name = "Сессия инвентаризации"
        verbose_name_plural = "Сессии инвентаризации"
        ordering = ["-applied_at", "-id"]

    def __str__(self):
        return self.number

    def save(self, *args, **kwargs):
        if not self.number:
            timestamp = timezone.localtime().strftime("%y%m%d")
            self.number = f"STK-{timestamp}-{uuid4().hex[:6].upper()}"
        super().save(*args, **kwargs)


class StocktakeLine(models.Model):
    class DiscrepancyReason(models.TextChoices):
        MATCH = "match", "Без расхождения"
        COUNT_ERROR = "count_error", "Ошибка пересчета"
        UNRECORDED_WRITE_OFF = "unrecorded_writeoff", "Неотраженное списание"
        UNRECORDED_RECEIPT = "unrecorded_receipt", "Неотраженный приход"
        PRODUCTION_GAP = "production_gap", "Неотраженный расход кухни"
        SPOILAGE = "spoilage", "Порча или усушка"
        OTHER = "other", "Другое"

    session = models.ForeignKey(
        StocktakeSession,
        on_delete=models.CASCADE,
        related_name="lines",
        verbose_name="Сессия инвентаризации",
    )
    ingredient = models.ForeignKey(
        Ingredient,
        on_delete=models.PROTECT,
        related_name="stocktake_lines",
        verbose_name="Ингредиент",
    )
    expected_quantity = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(ZERO)],
        verbose_name="Системный остаток",
    )
    actual_quantity = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(ZERO)],
        verbose_name="Фактический остаток",
    )
    discrepancy_reason = models.CharField(
        max_length=32,
        choices=DiscrepancyReason.choices,
        default=DiscrepancyReason.MATCH,
        verbose_name="Причина расхождения",
    )
    note = models.TextField(blank=True, verbose_name="Комментарий")

    class Meta:
        verbose_name = "Строка инвентаризации"
        verbose_name_plural = "Строки инвентаризации"
        ordering = ["ingredient__name"]
        constraints = [
            models.UniqueConstraint(
                fields=["session", "ingredient"],
                name="unique_stocktake_line_per_session",
            )
        ]

    def __str__(self):
        return f"{self.session.number}: {self.ingredient.name}"

    @property
    def difference_quantity(self):
        return (self.actual_quantity - self.expected_quantity).quantize(Decimal("0.01"))


class StockMovement(models.Model):
    class MovementType(models.TextChoices):
        RECEIPT = "receipt", "Приход"
        PRODUCTION = "production", "Списание на заказ"
        ORDER_RETURN = "order_return", "Возврат по отмене заказа"
        SPOILAGE = "spoilage", "Списание: порча"
        EXPIRY = "expiry", "Списание: срок годности"
        ADJUSTMENT = "adjustment", "Списание: корректировка"
        STOCKTAKE_SHORTAGE = "stocktake_out", "Инвентаризация: недостача"
        STOCKTAKE_SURPLUS = "stocktake_in", "Инвентаризация: излишек"

    ingredient = models.ForeignKey(
        Ingredient,
        on_delete=models.CASCADE,
        related_name="movements",
        verbose_name="Ингредиент",
    )
    batch = models.ForeignKey(
        StockBatch,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="movements",
        verbose_name="Партия",
    )
    order = models.ForeignKey(
        "orders.CustomerOrder",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="stock_movements",
        verbose_name="Заказ",
    )
    order_item = models.ForeignKey(
        "orders.CustomerOrderItem",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="stock_movements",
        verbose_name="Строка заказа",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="stock_movements",
        verbose_name="Создал",
    )
    movement_type = models.CharField(
        max_length=16,
        choices=MovementType.choices,
        verbose_name="Тип движения",
    )
    quantity = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
        verbose_name="Количество",
    )
    note = models.TextField(blank=True, verbose_name="Комментарий")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Создано")

    class Meta:
        verbose_name = "Движение склада"
        verbose_name_plural = "Движения склада"
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.ingredient.name} • {self.get_movement_type_display()} • {self.quantity}"
