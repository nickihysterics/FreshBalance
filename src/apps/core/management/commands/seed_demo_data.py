from __future__ import annotations

import random
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from apps.core.models import ActionLog, ShiftCashOperation, ShiftClosure, ShiftSession
from apps.inventory.models import (
    Ingredient,
    PurchaseOrder,
    PurchaseOrderItem,
    StockBatch,
    StockMovement,
    StocktakeLine,
    StocktakeSession,
    Supplier,
)
from apps.menu.models import MenuCategory, MenuItem, RecipeItem
from apps.orders.models import CustomerOrder, OrderPayment
from apps.orders.services import (
    cancel_order,
    create_backoffice_order,
    create_public_order,
    process_order_payment,
    refund_order,
    refund_order_item,
    transition_order_status,
)
from apps.staff.demo import DEMO_ACCOUNTS, DEMO_PASSWORD
from apps.staff.models import EmployeeProfile

ZERO = Decimal("0.00")


class Command(BaseCommand):
    help = "Создает демо-данные FreshBalance, включая историю за несколько месяцев."

    def add_arguments(self, parser):
        parser.add_argument(
            "--months",
            type=int,
            default=3,
            help="Сколько месяцев истории подготовить.",
        )
        parser.add_argument(
            "--reset",
            action="store_true",
            help="Удалить операционные демо-данные и пересоздать их заново.",
        )

    def handle(self, *args, **options):
        self.today = timezone.localdate()
        self.months = max(int(options["months"]), 1)
        self.random = random.Random(20260420)
        self.user_model = get_user_model()
        self.current_orders = {}

        with transaction.atomic():
            if options["reset"]:
                self._reset_operational_data()
            refs = self._seed_reference_data()
            orders_by_day = self._seed_order_history(refs)
            self._seed_procurement_history(refs)
            self._seed_stocktake_history(refs)
            self._seed_shift_history(refs, orders_by_day)
            self._tune_current_inventory(refs)
            self._rebuild_recent_action_log(refs)

        self.stdout.write(self.style.SUCCESS("Демо-данные FreshBalance созданы или обновлены."))
        self.stdout.write(
            (
                f"Период истории: {self.months} мес. "
                f"Заказов: {CustomerOrder.objects.count()}, "
                f"закупок: {PurchaseOrder.objects.count()}, "
                f"смен: {ShiftSession.objects.count()}."
            )
        )
        self.stdout.write("Демо-аккаунты сотрудников:")
        for account in DEMO_ACCOUNTS:
            self.stdout.write(f"  {account['username']} / {DEMO_PASSWORD} ({account['role'].label})")

    def _reset_operational_data(self):
        ActionLog.objects.all().delete()
        ShiftClosure.objects.all().delete()
        ShiftCashOperation.objects.all().delete()
        ShiftSession.objects.all().delete()
        StockMovement.objects.all().delete()
        StocktakeSession.objects.all().delete()
        PurchaseOrder.objects.all().delete()
        CustomerOrder.objects.all().delete()
        StockBatch.objects.all().delete()

    def _seed_reference_data(self):
        categories = {
            "Смузи": MenuCategory.objects.update_or_create(
                name="Смузи",
                defaults={
                    "description": "Напитки для энергии, восстановления и белкового перекуса.",
                    "sort_order": 10,
                    "is_active": True,
                },
            )[0],
            "Боулы": MenuCategory.objects.update_or_create(
                name="Боулы",
                defaults={
                    "description": "Сытные фитнес-позиции для завтрака и обеда.",
                    "sort_order": 20,
                    "is_active": True,
                },
            )[0],
            "Шейки": MenuCategory.objects.update_or_create(
                name="Шейки",
                defaults={
                    "description": "Восстановление после тренировки и быстрый набор белка.",
                    "sort_order": 30,
                    "is_active": True,
                },
            )[0],
        }

        ingredient_specs = [
            ("Шпинат", Ingredient.Unit.GRAM, "23.00", "2.90", "0.40", "3.60", "120.00", 3),
            ("Банан", Ingredient.Unit.GRAM, "89.00", "1.10", "0.30", "22.80", "250.00", 4),
            ("Греческий йогурт", Ingredient.Unit.GRAM, "59.00", "10.00", "0.40", "3.60", "450.00", 5),
            ("Протеин", Ingredient.Unit.GRAM, "380.00", "80.00", "3.00", "8.00", "120.00", 90),
            ("Овсянка", Ingredient.Unit.GRAM, "366.00", "12.00", "6.90", "56.00", "180.00", 180),
            ("Ягоды", Ingredient.Unit.GRAM, "57.00", "0.70", "0.30", "14.00", "90.00", 3),
            ("Арахисовая паста", Ingredient.Unit.GRAM, "588.00", "25.00", "50.00", "20.00", "60.00", 30),
            ("Манго", Ingredient.Unit.GRAM, "60.00", "0.80", "0.40", "15.00", "140.00", 2),
            ("Кокосовая вода", Ingredient.Unit.MILLILITER, "19.00", "0.70", "0.20", "3.70", "300.00", 10),
            ("Чиа", Ingredient.Unit.GRAM, "486.00", "17.00", "31.00", "42.00", "20.00", 180),
            ("Гранола", Ingredient.Unit.GRAM, "471.00", "10.00", "20.00", "64.00", "90.00", 120),
            ("Какао", Ingredient.Unit.GRAM, "228.00", "20.00", "14.00", "58.00", "25.00", 180),
        ]
        ingredients = {}
        for name, unit, kcal, proteins, fats, carbs, min_stock, shelf_life in ingredient_specs:
            ingredients[name] = Ingredient.objects.update_or_create(
                name=name,
                defaults={
                    "unit": unit,
                    "calories_per_100_units": Decimal(kcal),
                    "proteins_per_100_units": Decimal(proteins),
                    "fats_per_100_units": Decimal(fats),
                    "carbs_per_100_units": Decimal(carbs),
                    "min_stock_level": Decimal(min_stock),
                    "shelf_life_days": shelf_life,
                    "is_active": True,
                },
            )[0]

        suppliers = {
            "GreenFarm Logistics": Supplier.objects.update_or_create(
                name="GreenFarm Logistics",
                defaults={
                    "contact_name": "Екатерина Власова",
                    "phone": "+7 912 555-11-22",
                    "email": "supply@greenfarm.example",
                    "lead_time_days": 1,
                    "is_active": True,
                    "notes": "Фрукты, зелень и ягоды.",
                },
            )[0],
            "Protein Dairy": Supplier.objects.update_or_create(
                name="Protein Dairy",
                defaults={
                    "contact_name": "Артем Захаров",
                    "phone": "+7 912 555-33-44",
                    "email": "sales@proteindairy.example",
                    "lead_time_days": 2,
                    "is_active": True,
                    "notes": "Йогурты, крупы и белковые ингредиенты.",
                },
            )[0],
        }

        supplier_assignments = {
            "Шпинат": suppliers["GreenFarm Logistics"],
            "Банан": suppliers["GreenFarm Logistics"],
            "Ягоды": suppliers["GreenFarm Logistics"],
            "Манго": suppliers["GreenFarm Logistics"],
            "Кокосовая вода": suppliers["GreenFarm Logistics"],
            "Греческий йогурт": suppliers["Protein Dairy"],
            "Протеин": suppliers["Protein Dairy"],
            "Овсянка": suppliers["Protein Dairy"],
            "Арахисовая паста": suppliers["Protein Dairy"],
            "Чиа": suppliers["Protein Dairy"],
            "Гранола": suppliers["Protein Dairy"],
            "Какао": suppliers["Protein Dairy"],
        }
        for ingredient_name, supplier in supplier_assignments.items():
            ingredient = ingredients[ingredient_name]
            if ingredient.preferred_supplier_id != supplier.pk:
                ingredient.preferred_supplier = supplier
                ingredient.save(update_fields=["preferred_supplier"])

        menu_specs = [
            {
                "name": "Green Power Smoothie",
                "category": categories["Смузи"],
                "price": Decimal("330.00"),
                "output_weight": Decimal("360.00"),
                "preparation_time_minutes": 6,
                "description": "Шпинат, банан, йогурт и протеин для утреннего тонуса.",
                "sort_order": 10,
                "recipe": {
                    "Шпинат": Decimal("60.00"),
                    "Банан": Decimal("120.00"),
                    "Греческий йогурт": Decimal("180.00"),
                    "Протеин": Decimal("30.00"),
                },
            },
            {
                "name": "Berry Charge Smoothie",
                "category": categories["Смузи"],
                "price": Decimal("340.00"),
                "output_weight": Decimal("350.00"),
                "preparation_time_minutes": 6,
                "description": "Ягоды, банан, йогурт и протеин для восстановления после кардио.",
                "sort_order": 20,
                "recipe": {
                    "Ягоды": Decimal("80.00"),
                    "Банан": Decimal("100.00"),
                    "Греческий йогурт": Decimal("160.00"),
                    "Протеин": Decimal("30.00"),
                },
            },
            {
                "name": "Mango Recovery Shake",
                "category": categories["Шейки"],
                "price": Decimal("355.00"),
                "output_weight": Decimal("420.00"),
                "preparation_time_minutes": 7,
                "description": "Манго, кокосовая вода и протеин. В текущем дне должен уходить в стоп-лист.",
                "sort_order": 30,
                "recipe": {
                    "Манго": Decimal("180.00"),
                    "Кокосовая вода": Decimal("220.00"),
                    "Протеин": Decimal("30.00"),
                },
            },
            {
                "name": "Protein Oat Bowl",
                "category": categories["Боулы"],
                "price": Decimal("360.00"),
                "output_weight": Decimal("390.00"),
                "preparation_time_minutes": 9,
                "description": "Овсянка, йогурт, ягоды и арахисовая паста.",
                "sort_order": 40,
                "recipe": {
                    "Овсянка": Decimal("80.00"),
                    "Греческий йогурт": Decimal("150.00"),
                    "Ягоды": Decimal("70.00"),
                    "Арахисовая паста": Decimal("15.00"),
                },
            },
            {
                "name": "Peanut Banana Bowl",
                "category": categories["Боулы"],
                "price": Decimal("350.00"),
                "output_weight": Decimal("410.00"),
                "preparation_time_minutes": 8,
                "description": "Овсяная база с бананом, гранолой и арахисовой пастой.",
                "sort_order": 50,
                "recipe": {
                    "Овсянка": Decimal("75.00"),
                    "Банан": Decimal("130.00"),
                    "Греческий йогурт": Decimal("140.00"),
                    "Арахисовая паста": Decimal("18.00"),
                    "Гранола": Decimal("35.00"),
                },
            },
            {
                "name": "Cocoa Protein Shake",
                "category": categories["Шейки"],
                "price": Decimal("345.00"),
                "output_weight": Decimal("380.00"),
                "preparation_time_minutes": 7,
                "description": "Кокосовая вода, какао, банан и двойной акцент на белок.",
                "sort_order": 60,
                "recipe": {
                    "Кокосовая вода": Decimal("220.00"),
                    "Банан": Decimal("110.00"),
                    "Протеин": Decimal("35.00"),
                    "Какао": Decimal("12.00"),
                },
            },
        ]

        menu_items = {}
        for spec in menu_specs:
            item, _ = MenuItem.objects.update_or_create(
                name=spec["name"],
                defaults={
                    "category": spec["category"],
                    "price": spec["price"],
                    "output_weight": spec["output_weight"],
                    "preparation_time_minutes": spec["preparation_time_minutes"],
                    "description": spec["description"],
                    "sort_order": spec["sort_order"],
                    "is_featured": True,
                    "is_published": True,
                },
            )
            menu_items[spec["name"]] = item
            existing_recipe_ids = set()
            for ingredient_name, quantity in spec["recipe"].items():
                recipe_item, _ = RecipeItem.objects.update_or_create(
                    menu_item=item,
                    ingredient=ingredients[ingredient_name],
                    defaults={"quantity": quantity},
                )
                existing_recipe_ids.add(recipe_item.pk)
            RecipeItem.objects.filter(menu_item=item).exclude(pk__in=existing_recipe_ids).delete()

        users = {}
        for account in DEMO_ACCOUNTS:
            user, _ = self.user_model.objects.get_or_create(username=account["username"])
            user.first_name = account["first_name"]
            user.last_name = account["last_name"]
            user.is_active = True
            user.is_staff = True
            user.set_password(DEMO_PASSWORD)
            user.save()
            EmployeeProfile.objects.update_or_create(
                user=user,
                defaults={
                    "role": account["role"],
                    "phone": account["phone"],
                    "hired_at": self.today - timedelta(days=90 + self.random.randint(10, 120)),
                    "is_active": True,
                },
            )
            users[account["username"]] = user

        # Исторические заказы расходуют этот буфер, а в конце сидирования остатки
        # приводятся к демо-снимку текущего дня через _tune_current_inventory.
        current_batch_specs = [
            ("Шпинат", "CUR-SPIN", "180000.00", self.today + timedelta(days=6), "GreenFarm Logistics"),
            ("Банан", "CUR-BAN", "420000.00", self.today + timedelta(days=8), "GreenFarm Logistics"),
            ("Греческий йогурт", "CUR-YOG", "420000.00", self.today + timedelta(days=10), "Protein Dairy"),
            ("Протеин", "CUR-PRO", "160000.00", self.today + timedelta(days=180), "Protein Dairy"),
            ("Овсянка", "CUR-OAT", "220000.00", self.today + timedelta(days=180), "Protein Dairy"),
            ("Ягоды", "CUR-BER", "140000.00", self.today + timedelta(days=5), "GreenFarm Logistics"),
            ("Арахисовая паста", "CUR-PNT", "70000.00", self.today + timedelta(days=60), "Protein Dairy"),
            ("Манго", "CUR-MAN", "150000.00", self.today + timedelta(days=4), "GreenFarm Logistics"),
            ("Кокосовая вода", "CUR-COC", "260000.00", self.today + timedelta(days=20), "GreenFarm Logistics"),
            ("Чиа", "CUR-CHI", "18000.00", self.today + timedelta(days=180), "Protein Dairy"),
            ("Гранола", "CUR-GRA", "70000.00", self.today + timedelta(days=160), "Protein Dairy"),
            ("Какао", "CUR-COA", "18000.00", self.today + timedelta(days=180), "Protein Dairy"),
        ]
        active_batches = {}
        for ingredient_name, batch_code, quantity, expires_at, supplier_name in current_batch_specs:
            batch, _ = StockBatch.objects.update_or_create(
                batch_code=batch_code,
                ingredient=ingredients[ingredient_name],
                defaults={
                    "supplier": supplier_name,
                    "quantity_received": Decimal(quantity),
                    "quantity_remaining": Decimal(quantity),
                    "received_at": self._aware_dt(self.today - timedelta(days=2), 6, 30),
                    "expires_at": expires_at,
                    "notes": "Базовый демо-остаток для активного периода.",
                },
            )
            active_batches[ingredient_name] = batch

        return {
            "categories": categories,
            "ingredients": ingredients,
            "menu_items": menu_items,
            "users": users,
            "suppliers": suppliers,
            "active_batches": active_batches,
        }
