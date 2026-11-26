from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models

from apps.inventory.models import Ingredient

ZERO = Decimal("0.00")
HUNDRED = Decimal("100")


class MenuCategory(models.Model):
    name = models.CharField(max_length=120, unique=True, verbose_name="Категория")
    description = models.TextField(blank=True, verbose_name="Описание")
    sort_order = models.PositiveIntegerField(default=0, verbose_name="Порядок")
    is_active = models.BooleanField(default=True, verbose_name="Активна")

    class Meta:
        verbose_name = "Категория меню"
        verbose_name_plural = "Категории меню"
        ordering = ["sort_order", "name"]

    def __str__(self):
        return self.name


class MenuItem(models.Model):
    category = models.ForeignKey(
        MenuCategory,
        on_delete=models.PROTECT,
        related_name="items",
        verbose_name="Категория",
    )
    name = models.CharField(max_length=140, unique=True, verbose_name="Позиция")
    description = models.TextField(blank=True, verbose_name="Описание")
    price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(ZERO)],
        verbose_name="Цена",
    )
    output_weight = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        validators=[MinValueValidator(ZERO)],
        verbose_name="Выход порции",
        help_text="Вес или объем готовой порции.",
    )
    preparation_time_minutes = models.PositiveIntegerField(
        default=10,
        verbose_name="Время приготовления, мин",
    )
    manual_stop_list = models.BooleanField(default=False, verbose_name="Ручной стоп-лист")
    is_featured = models.BooleanField(default=False, verbose_name="Показывать на витрине")
    is_published = models.BooleanField(default=True, verbose_name="Опубликована")
    sort_order = models.PositiveIntegerField(default=0, verbose_name="Порядок")

    class Meta:
        verbose_name = "Позиция меню"
        verbose_name_plural = "Позиции меню"
        ordering = ["sort_order", "name"]

    def __str__(self):
        return self.name

    def _recipe_items_list(self):
        prefetched_recipe_items = getattr(self, "_prefetched_objects_cache", {}).get("recipe_items")
        if prefetched_recipe_items is not None:
            return list(prefetched_recipe_items)
        return list(self.recipe_items.select_related("ingredient").all())

    def _recipe_total(self, nutrient_field):
        total = ZERO
        for recipe_item in self._recipe_items_list():
            nutrient_value = getattr(recipe_item.ingredient, nutrient_field)
            total += recipe_item.quantity * nutrient_value / HUNDRED
        return total.quantize(Decimal("0.01"))

    @property
    def calories(self):
        return self._recipe_total("calories_per_100_units")

    @property
    def proteins(self):
        return self._recipe_total("proteins_per_100_units")

    @property
    def fats(self):
        return self._recipe_total("fats_per_100_units")

    @property
    def carbs(self):
        return self._recipe_total("carbs_per_100_units")

    @property
    def available_portions(self):
        if self.manual_stop_list:
            return ZERO

        recipe_items = self._recipe_items_list()
        if not recipe_items:
            return ZERO

        possible_portions = []
        for recipe_item in recipe_items:
            if not recipe_item.ingredient.is_active:
                possible_portions.append(ZERO)
                continue
            if recipe_item.quantity <= ZERO:
                continue
            possible_portions.append(recipe_item.ingredient.available_quantity / recipe_item.quantity)

        if not possible_portions:
            return ZERO

        return min(possible_portions).quantize(Decimal("0.01"))

    def get_availability_issues(self, portions=1):
        requested_portions = Decimal(str(portions))
        if requested_portions <= ZERO:
            return []

        issues = []
        if self.manual_stop_list:
            issues.append(
                {
                    "code": "manual_stop_list",
                    "message": "Позиция вручную отправлена в стоп-лист.",
                }
            )

        if not self.is_published:
            issues.append(
                {
                    "code": "not_published",
                    "message": "Позиция снята с публикации и недоступна для оформления.",
                }
            )

        recipe_items = self._recipe_items_list()
        if not recipe_items:
            issues.append(
                {
                    "code": "recipe_missing",
                    "message": "Технологическая карта не заполнена.",
                }
            )
            return issues

        for recipe_item in recipe_items:
            ingredient = recipe_item.ingredient
            if not ingredient.is_active:
                issues.append(
                    {
                        "code": "ingredient_inactive",
                        "ingredient": ingredient,
                        "message": f"{ingredient.name}: ингредиент архивирован и недоступен для производства.",
                    }
                )
                continue
            required_quantity = (recipe_item.quantity * requested_portions).quantize(Decimal("0.01"))
            available_quantity = ingredient.available_quantity
            if available_quantity >= required_quantity:
                continue

            expired_quantity = ingredient.expired_quantity
            unit_label = ingredient.get_unit_display()
            if available_quantity <= ZERO and expired_quantity > ZERO:
                message = (
                    f"{ingredient.name}: доступные партии отсутствуют, "
                    f"на остатке только просроченные партии ({expired_quantity} {unit_label})."
                )
                code = "expired_stock_only"
            else:
                message = (
                    f"{ingredient.name}: нужно {required_quantity} {unit_label}, "
                    f"доступно {available_quantity} {unit_label}."
                )
                code = "insufficient_stock"

            issues.append(
                {
                    "code": code,
                    "ingredient": ingredient,
                    "required_quantity": required_quantity,
                    "available_quantity": available_quantity,
                    "expired_quantity": expired_quantity,
                    "message": message,
                }
            )

        return issues

    @property
    def availability_issues(self):
        return self.get_availability_issues()

    @property
    def stop_list_reason_labels(self):
        return [issue["message"] for issue in self.availability_issues]

    def can_prepare(self, portions=1):
        return not self.get_availability_issues(portions=portions)

    @property
    def is_on_stop_list(self):
        return not self.can_prepare()

    def consume_ingredients(self, portions=1):
        requested_portions = Decimal(str(portions))
        if not self.can_prepare(requested_portions):
            raise ValueError(f"Позиция '{self.name}' недоступна для приготовления.")

        consumption_records = []
        for recipe_item in self._recipe_items_list():
            quantity = recipe_item.quantity * requested_portions
            deductions = recipe_item.ingredient.consume(quantity)
            consumption_records.append(
                {
                    "ingredient": recipe_item.ingredient,
                    "quantity": quantity,
                    "deductions": deductions,
                    "menu_item_name": self.name,
                    "portions": str(portions),
                }
            )
        return consumption_records


class RecipeItem(models.Model):
    menu_item = models.ForeignKey(
        MenuItem,
        on_delete=models.CASCADE,
        related_name="recipe_items",
        verbose_name="Позиция меню",
    )
    ingredient = models.ForeignKey(
        Ingredient,
        on_delete=models.PROTECT,
        related_name="recipe_items",
        verbose_name="Ингредиент",
    )
    quantity = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
        verbose_name="Количество",
        help_text="В тех же единицах, что и у ингредиента.",
    )

    class Meta:
        verbose_name = "Строка техкарты"
        verbose_name_plural = "Строки техкарты"
        ordering = ["menu_item__name", "ingredient__name"]
        constraints = [
            models.UniqueConstraint(
                fields=["menu_item", "ingredient"],
                name="unique_recipe_item_per_menu_item",
            )
        ]

    def __str__(self):
        return f"{self.menu_item.name}: {self.ingredient.name}"

    @property
    def unit(self):
        return self.ingredient.get_unit_display()
