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

    def _seed_order_history(self, refs):
        start_day = self.today - timedelta(days=self.months * 30 - 1)
        orders_by_day = defaultdict(list)
        for day_index in range((self.today - start_day).days):
            day = start_day + timedelta(days=day_index)
            count = 3 + self.random.randint(0, 2) + (1 if day.weekday() >= 5 else 0)
            for slot in range(count):
                order, kind = self._create_historical_order(refs, day, slot)
                orders_by_day[day].append(order)
                if kind in {"split_paid_completed", "partial_refund_completed"}:
                    self.current_orders.setdefault("notable_history", []).append(order)

        for label, spec in self._today_order_specs(refs).items():
            order = self._create_today_order(refs, label, spec)
            orders_by_day[self.today].append(order)
            self.current_orders[label] = order

        return orders_by_day

    def _today_order_specs(self, refs):
        return {
            "public_queue": {
                "source": CustomerOrder.Source.WEBSITE,
                "items": [("Berry Charge Smoothie", 1), ("Protein Oat Bowl", 1)],
                "flow": "queue",
                "created": self._aware_dt(self.today, 9, 10),
            },
            "desk_partial_payment": {
                "source": CustomerOrder.Source.BACKOFFICE,
                "items": [("Peanut Banana Bowl", 1), ("Cocoa Protein Shake", 1)],
                "flow": "partial_payment",
                "created": self._aware_dt(self.today, 9, 25),
            },
            "kitchen_preparing": {
                "source": CustomerOrder.Source.BACKOFFICE,
                "items": [("Green Power Smoothie", 2)],
                "flow": "preparing",
                "created": self._aware_dt(self.today, 10, 5),
            },
            "kitchen_ready": {
                "source": CustomerOrder.Source.BACKOFFICE,
                "items": [("Protein Oat Bowl", 1), ("Berry Charge Smoothie", 1)],
                "flow": "ready",
                "created": self._aware_dt(self.today, 11, 20),
            },
            "completed_split": {
                "source": CustomerOrder.Source.BACKOFFICE,
                "items": [("Cocoa Protein Shake", 1), ("Peanut Banana Bowl", 1)],
                "flow": "split_paid_completed",
                "created": self._aware_dt(self.today, 12, 0),
            },
            "completed_partial_refund": {
                "source": CustomerOrder.Source.BACKOFFICE,
                "items": [("Green Power Smoothie", 2)],
                "flow": "partial_refund_completed",
                "created": self._aware_dt(self.today, 13, 10),
            },
            "cancelled_paid": {
                "source": CustomerOrder.Source.BACKOFFICE,
                "items": [("Mango Recovery Shake", 1)],
                "flow": "cancelled_refunded",
                "created": self._aware_dt(self.today, 14, 5),
            },
        }

    def _create_historical_order(self, refs, day, slot):
        source = (
            CustomerOrder.Source.WEBSITE
            if self.random.random() < 0.28
            else CustomerOrder.Source.BACKOFFICE
        )
        kind_pool = [
            ("completed_paid", 58),
            ("website_completed", 17),
            ("cancelled_unpaid", 7),
            ("cancelled_refunded", 4),
            ("refunded_completed", 4),
            ("split_paid_completed", 5),
            ("partial_refund_completed", 5),
        ]
        if source == CustomerOrder.Source.WEBSITE:
            flow = "website_completed"
        else:
            choices, weights = zip(*kind_pool)
            flow = self.random.choices(choices, weights=weights, k=1)[0]

        items = self._pick_menu_items(refs, minimum=1, maximum=2)
        created_at = self._aware_dt(day, 8 + (slot % 10), self.random.choice([5, 15, 25, 35, 45]))
        order = self._run_order_flow(refs, source=source, items=items, flow=flow, created_at=created_at)
        return order, flow

    def _create_today_order(self, refs, label, spec):
        return self._run_order_flow(
            refs,
            source=spec["source"],
            items=spec["items"],
            flow=spec["flow"],
            created_at=spec["created"],
            customer_prefix=label.replace("_", " ").title(),
        )

    def _pick_menu_items(self, refs, *, minimum=1, maximum=2):
        menu_pool = [
            "Green Power Smoothie",
            "Berry Charge Smoothie",
            "Protein Oat Bowl",
            "Peanut Banana Bowl",
            "Cocoa Protein Shake",
            "Mango Recovery Shake",
        ]
        count = self.random.randint(minimum, maximum)
        item_names = self.random.sample(menu_pool, count)
        result = []
        for name in item_names:
            result.append((name, 1 + (1 if self.random.random() < 0.35 else 0)))
        return result

    def _run_order_flow(self, refs, *, source, items, flow, created_at, customer_prefix="Гость"):
        waiter = refs["users"]["waiter"]
        manager = refs["users"]["manager"]
        barista = refs["users"]["barista"]
        menu_items = refs["menu_items"]
        selected_items = [(menu_items[name], quantity) for name, quantity in items]

        customer_name = f"{customer_prefix} {self.random.randint(11, 98)}"
        phone = f"+7900{self.random.randint(1000000, 9999999)}"
        comment = self.random.choice(
            [
                "",
                "Без трубочки",
                "Подать без сахара",
                "Упаковать навынос",
                "Сначала шейк, потом боул",
            ]
        )

        if source == CustomerOrder.Source.WEBSITE:
            order = create_public_order(
                {
                    "customer_name": customer_name,
                    "phone": phone,
                    "comment": comment,
                },
                selected_items,
            )
        else:
            order = create_backoffice_order(
                {
                    "customer_name": customer_name,
                    "phone": phone,
                    "comment": comment,
                    "mark_as_paid": False,
                    "payment_method": "",
                },
                selected_items,
                actor=waiter,
            )

        payments = []
        final_time = created_at
        payment_cursor = created_at + timedelta(minutes=5)
        prep_time = created_at + timedelta(minutes=12)
        ready_time = created_at + timedelta(minutes=20)
        completed_time = created_at + timedelta(minutes=28)
        cancellation_time = created_at + timedelta(minutes=14)
        refund_time = created_at + timedelta(minutes=40)

        if flow in {"completed_paid", "website_completed", "preparing", "ready"}:
            if order.payment_status != CustomerOrder.PaymentStatus.PAID:
                payments.append(
                    process_order_payment(
                        order,
                        payment_method=self.random.choice(
                            [
                                CustomerOrder.PaymentMethod.CASH,
                                CustomerOrder.PaymentMethod.CARD,
                                CustomerOrder.PaymentMethod.SBP,
                            ]
                        ),
                        actor=waiter,
                    )
                )
            if flow in {"completed_paid", "website_completed", "preparing", "ready"}:
                transition_order_status(order, CustomerOrder.Status.PREPARING, actor=barista)
                final_time = prep_time
            if flow in {"completed_paid", "website_completed", "ready"}:
                transition_order_status(order, CustomerOrder.Status.READY, actor=barista)
                final_time = ready_time
            if flow in {"completed_paid", "website_completed"}:
                transition_order_status(order, CustomerOrder.Status.COMPLETED, actor=barista)
                final_time = completed_time

        elif flow == "partial_payment":
            payments.append(
                process_order_payment(
                    order,
                    payment_method=CustomerOrder.PaymentMethod.CASH,
                    amount=Decimal("160.00"),
                    actor=waiter,
                    note="Часть оплаты на стойке.",
                )
            )
            final_time = payment_cursor

        elif flow == "split_paid_completed":
            first_amount = (order.total_amount / Decimal("2")).quantize(Decimal("0.01"))
            payments.append(
                process_order_payment(
                    order,
                    payment_method=CustomerOrder.PaymentMethod.CASH,
                    amount=first_amount,
                    actor=waiter,
                    note="Первая часть оплаты.",
                )
            )
            payments.append(
                process_order_payment(
                    order,
                    payment_method=CustomerOrder.PaymentMethod.CARD,
                    amount=order.total_amount - first_amount,
                    actor=waiter,
                    note="Вторая часть оплаты.",
                )
            )
            transition_order_status(order, CustomerOrder.Status.PREPARING, actor=barista)
            transition_order_status(order, CustomerOrder.Status.READY, actor=barista)
            transition_order_status(order, CustomerOrder.Status.COMPLETED, actor=barista)
            final_time = completed_time

        elif flow == "cancelled_unpaid":
            cancel_order(order, actor=manager)
            final_time = cancellation_time

        elif flow == "cancelled_refunded":
            payments.append(
                process_order_payment(
                    order,
                    payment_method=self.random.choice(
                        [
                            CustomerOrder.PaymentMethod.CARD,
                            CustomerOrder.PaymentMethod.SBP,
                        ]
                    ),
                    actor=waiter,
                )
            )
            cancel_order(order, actor=manager)
            final_time = cancellation_time

        elif flow == "refunded_completed":
            payments.append(
                process_order_payment(
                    order,
                    payment_method=self.random.choice(
                        [
                            CustomerOrder.PaymentMethod.CASH,
                            CustomerOrder.PaymentMethod.CARD,
                            CustomerOrder.PaymentMethod.SBP,
                        ]
                    ),
                    actor=waiter,
                )
            )
            transition_order_status(order, CustomerOrder.Status.PREPARING, actor=barista)
            transition_order_status(order, CustomerOrder.Status.READY, actor=barista)
            transition_order_status(order, CustomerOrder.Status.COMPLETED, actor=barista)
            refund_order(order, actor=manager, note="Исторический полный возврат для демо.")
            final_time = refund_time

        elif flow == "partial_refund_completed":
            payments.append(
                process_order_payment(
                    order,
                    payment_method=self.random.choice(
                        [
                            CustomerOrder.PaymentMethod.CARD,
                            CustomerOrder.PaymentMethod.SBP,
                        ]
                    ),
                    actor=waiter,
                )
            )
            transition_order_status(order, CustomerOrder.Status.PREPARING, actor=barista)
            transition_order_status(order, CustomerOrder.Status.READY, actor=barista)
            transition_order_status(order, CustomerOrder.Status.COMPLETED, actor=barista)
            order_item = order.items.order_by("id").first()
            refund_quantity = 1 if order_item.quantity == 1 else min(1, order_item.active_quantity)
            refund_order_item(
                order_item,
                quantity=refund_quantity,
                actor=manager,
                external_reference=f"refund-demo-{order.pk}",
                note="Демо-частичный возврат.",
            )
            final_time = refund_time

        elif flow == "queue":
            final_time = payment_cursor

        else:
            raise ValueError(f"Unknown flow: {flow}")

        self._backdate_order(order, created_at=created_at, final_time=final_time)
        return order

    def _backdate_order(self, order, *, created_at, final_time):
        payments = list(order.payments.order_by("id"))
        charges = [payment for payment in payments if payment.is_charge]
        refunds = [payment for payment in payments if payment.is_refund]
        charge_times = [created_at + timedelta(minutes=5 + index * 7) for index, _ in enumerate(charges)]
        refund_times = [final_time if refunds else None]

        for index, payment in enumerate(charges):
            processed_at = charge_times[index]
            self._update_instance(
                payment,
                processed_at=processed_at,
                created_at=processed_at,
                number=self._payment_number(payment, processed_at),
            )
        for index, payment in enumerate(refunds):
            processed_at = final_time + timedelta(minutes=index)
            self._update_instance(
                payment,
                processed_at=processed_at,
                created_at=processed_at,
                number=self._payment_number(payment, processed_at),
            )

        movement_times = {
            StockMovement.MovementType.PRODUCTION: created_at + timedelta(minutes=1),
            StockMovement.MovementType.ORDER_RETURN: final_time,
        }
        for movement in order.stock_movements.all():
            target_time = movement_times.get(movement.movement_type, created_at + timedelta(minutes=1))
            self._update_instance(movement, created_at=target_time)

        paid_at = charge_times[-1] if charges and order.payment_status in {
            CustomerOrder.PaymentStatus.PAID,
            CustomerOrder.PaymentStatus.REFUNDED,
        } else None
        refunded_at = final_time if refunds and order.payment_status == CustomerOrder.PaymentStatus.REFUNDED else None

        self._update_instance(
            order,
            order_number=self._order_number(order, created_at),
            created_at=created_at,
            updated_at=final_time,
            paid_at=paid_at,
            refunded_at=refunded_at,
        )
