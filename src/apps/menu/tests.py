from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from apps.inventory.models import Ingredient, StockBatch
from apps.menu.models import MenuCategory, MenuItem, RecipeItem


class MenuItemMetricsTests(TestCase):
    def setUp(self):
        self.category = MenuCategory.objects.create(name="Смузи")
        self.banana = Ingredient.objects.create(
            name="Банан",
            unit=Ingredient.Unit.GRAM,
            calories_per_100_units=Decimal("89.00"),
            proteins_per_100_units=Decimal("1.10"),
            carbs_per_100_units=Decimal("22.80"),
        )
        self.yogurt = Ingredient.objects.create(
            name="Греческий йогурт",
            unit=Ingredient.Unit.GRAM,
            calories_per_100_units=Decimal("59.00"),
            proteins_per_100_units=Decimal("10.00"),
            fats_per_100_units=Decimal("0.40"),
            carbs_per_100_units=Decimal("3.60"),
        )
        StockBatch.objects.create(
            ingredient=self.banana,
            quantity_received=Decimal("400.00"),
            quantity_remaining=Decimal("400.00"),
            expires_at=timezone.localdate() + timedelta(days=2),
        )
        StockBatch.objects.create(
            ingredient=self.yogurt,
            quantity_received=Decimal("400.00"),
            quantity_remaining=Decimal("400.00"),
            expires_at=timezone.localdate() + timedelta(days=2),
        )

    def test_calories_are_calculated_from_recipe(self):
        item = MenuItem.objects.create(
            category=self.category,
            name="Banana Protein",
            price=Decimal("320.00"),
            output_weight=Decimal("300.00"),
        )
        RecipeItem.objects.create(menu_item=item, ingredient=self.banana, quantity=Decimal("120.00"))
        RecipeItem.objects.create(menu_item=item, ingredient=self.yogurt, quantity=Decimal("180.00"))

        self.assertEqual(item.calories, Decimal("213.00"))
        self.assertTrue(item.can_prepare())

    def test_item_goes_to_stop_list_when_stock_is_insufficient(self):
        item = MenuItem.objects.create(
            category=self.category,
            name="Big Banana Protein",
            price=Decimal("350.00"),
            output_weight=Decimal("500.00"),
        )
        RecipeItem.objects.create(menu_item=item, ingredient=self.banana, quantity=Decimal("450.00"))

        self.assertTrue(item.is_on_stop_list)

    def test_item_reports_expired_batches_as_stop_list_reason(self):
        mango = Ingredient.objects.create(
            name="Манго",
            unit=Ingredient.Unit.GRAM,
            calories_per_100_units=Decimal("60.00"),
        )
        StockBatch.objects.create(
            ingredient=mango,
            quantity_received=Decimal("300.00"),
            quantity_remaining=Decimal("300.00"),
            expires_at=timezone.localdate() - timedelta(days=1),
        )

        item = MenuItem.objects.create(
            category=self.category,
            name="Mango Recovery",
            price=Decimal("340.00"),
            output_weight=Decimal("280.00"),
        )
        RecipeItem.objects.create(menu_item=item, ingredient=mango, quantity=Decimal("150.00"))

        self.assertTrue(item.is_on_stop_list)
        self.assertEqual(mango.expired_quantity, Decimal("300.00"))
        self.assertTrue(item.stop_list_reason_labels)
        self.assertIn("только просроченные партии", item.stop_list_reason_labels[0])

    def test_archived_ingredient_makes_item_unavailable(self):
        item = MenuItem.objects.create(
            category=self.category,
            name="Archived Yogurt Smoothie",
            price=Decimal("330.00"),
            output_weight=Decimal("300.00"),
        )
        RecipeItem.objects.create(menu_item=item, ingredient=self.yogurt, quantity=Decimal("120.00"))

        self.assertTrue(item.can_prepare())

        self.yogurt.is_active = False
        self.yogurt.save(update_fields=["is_active"])

        self.assertFalse(item.can_prepare())
        self.assertEqual(item.available_portions, Decimal("0.00"))
        self.assertIn("ингредиент архивирован", item.stop_list_reason_labels[0].lower())
