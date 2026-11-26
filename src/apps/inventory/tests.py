from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from apps.inventory.models import Ingredient, StockBatch


class IngredientAvailabilityTests(TestCase):
    def test_available_quantity_ignores_expired_batches(self):
        ingredient = Ingredient.objects.create(
            name="Банан",
            unit=Ingredient.Unit.GRAM,
            calories_per_100_units=Decimal("89.00"),
        )
        StockBatch.objects.create(
            ingredient=ingredient,
            quantity_received=Decimal("500.00"),
            quantity_remaining=Decimal("300.00"),
            expires_at=timezone.localdate() - timedelta(days=1),
        )
        StockBatch.objects.create(
            ingredient=ingredient,
            quantity_received=Decimal("400.00"),
            quantity_remaining=Decimal("250.00"),
            expires_at=timezone.localdate() + timedelta(days=3),
        )

        self.assertEqual(ingredient.available_quantity, Decimal("250.00"))
