import csv
import io
import os
import tempfile
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from asgiref.sync import async_to_sync, sync_to_async
from channels.testing import WebsocketCommunicator
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import CommandError
from django.core.management import call_command
from django.test import TestCase
from django.test.utils import override_settings
from django.urls import reverse
from django.utils import timezone
from django_tailwind_cli.config import CSSEntry
from openpyxl import load_workbook

from apps.core.management.commands.tailwind import (
    _iter_tailwind_source_files,
    _should_rebuild_entry,
    _write_source_fingerprint,
)
from apps.core.models import (
    ActionLog,
    BackofficeAlertAcknowledgement,
    BackofficeNotificationPreset,
    ShiftCashOperation,
    ShiftClosure,
    ShiftSession,
)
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
    create_backoffice_order,
    create_public_order,
    process_order_refund,
    transition_order_status,
)
from apps.staff.models import EmployeeProfile
from workspace.asgi import application


class CoreViewTests(TestCase):
    def test_home_page_is_available(self):
        response = self.client.get(reverse("home"))

        self.assertEqual(response.status_code, 200)

    def test_frontend_test_page_is_available(self):
        response = self.client.get(reverse("frontend_test"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Frontend Live Test")

    def test_health_endpoint_returns_ok(self):
        response = self.client.get(reverse("health"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")

    def test_ready_endpoint_returns_ok(self):
        response = self.client.get(reverse("ready"))

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertIn("database", payload["checks"])
        self.assertIn("cache", payload["checks"])

    def test_ready_endpoint_returns_503_when_runtime_dependency_fails(self):
        with patch(
            "apps.core.views.build_readiness_report",
            return_value={
                "ok": False,
                "status": "degraded",
                "project": "freshbalance",
                "environment": "test",
                "timestamp": "2026-04-20T00:00:00+00:00",
                "checks": {
                    "database": {"ok": True},
                    "cache": {"ok": False, "error": "RuntimeError: cache unavailable"},
                },
            },
        ):
            response = self.client.get(reverse("ready"))

        self.assertEqual(response.status_code, 503)
        self.assertFalse(response.json()["ok"])

    @override_settings(
        SECRET_KEY="release-safe-secret",
        ALLOWED_HOSTS=["freshbalance.example"],
        ENVIRONMENT="production",
        DEBUG=False,
    )
    def test_preflight_release_passes_with_safe_settings(self):
        stdout = io.StringIO()
        with patch(
            "apps.core.management.commands.preflight_release.build_readiness_report",
            return_value={
                "ok": True,
                "status": "ok",
                "project": "freshbalance",
                "environment": "production",
                "timestamp": "2026-04-20T00:00:00+00:00",
                "checks": {
                    "database": {"ok": True},
                    "cache": {"ok": True},
                },
            },
        ):
            call_command("preflight_release", "--skip-deploy-check", stdout=stdout)

        self.assertIn("Pre-release checks passed", stdout.getvalue())

    def test_preflight_release_fails_with_unsafe_secret(self):
        with self.assertRaisesMessage(CommandError, "DJANGO_SECRET_KEY"):
            call_command("preflight_release", "--skip-deploy-check", "--skip-cache")

    def test_startapp_defaults_to_src_apps_directory(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            apps_root = Path(tmp_dir) / "src"
            with override_settings(APPS_DIR=apps_root):
                call_command("startapp", "sampleapp", verbosity=0)

            self.assertTrue((apps_root / "apps" / "sampleapp" / "apps.py").exists())
            self.assertTrue((apps_root / "apps" / "sampleapp" / "migrations" / "__init__.py").exists())

    def test_tailwind_rebuilds_when_template_is_newer_than_output(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            base_dir = Path(tmp_dir)
            src_css = base_dir / "src" / "workspace" / "tailwind.src.css"
            dist_css = base_dir / "assets" / "css" / "tailwind.css"
            template = base_dir / "src" / "apps" / "sampleapp" / "templates" / "sampleapp" / "page.html"
            entry = CSSEntry("tailwind", src_css, dist_css, "css/tailwind.css")

            src_css.parent.mkdir(parents=True, exist_ok=True)
            dist_css.parent.mkdir(parents=True, exist_ok=True)
            template.parent.mkdir(parents=True, exist_ok=True)

            src_css.write_text('@import "tailwindcss";\n')
            dist_css.write_text("built")
            template.write_text('<div class="text-brand-700"></div>\n')

            self.assertTrue(_should_rebuild_entry(base_dir, entry))

    def test_tailwind_skips_rebuild_when_output_is_newest(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            base_dir = Path(tmp_dir)
            src_css = base_dir / "src" / "workspace" / "tailwind.src.css"
            dist_css = base_dir / "assets" / "css" / "tailwind.css"
            template = base_dir / "templates" / "base.html"
            entry = CSSEntry("tailwind", src_css, dist_css, "css/tailwind.css")

            src_css.parent.mkdir(parents=True, exist_ok=True)
            dist_css.parent.mkdir(parents=True, exist_ok=True)
            template.parent.mkdir(parents=True, exist_ok=True)

            src_css.write_text('@import "tailwindcss";\n')
            template.write_text('<div class="text-brand-700"></div>\n')
            dist_css.write_text("built")
            _write_source_fingerprint(base_dir, entry)

            newest_time = dist_css.stat().st_mtime_ns + 2_000_000_000
            older_time = dist_css.stat().st_mtime_ns - 2_000_000_000
            src_css.touch()
            template.touch()
            dist_css.touch()
            os.utime(src_css, ns=(older_time, older_time))
            os.utime(template, ns=(older_time, older_time))
            os.utime(dist_css, ns=(newest_time, newest_time))

            self.assertFalse(_should_rebuild_entry(base_dir, entry))

    def test_tailwind_watch_sources_exclude_generated_output(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            base_dir = Path(tmp_dir)
            src_css = base_dir / "src" / "workspace" / "tailwind.src.css"
            dist_css = base_dir / "assets" / "css" / "tailwind.css"
            template = base_dir / "templates" / "base.html"
            entry = CSSEntry("tailwind", src_css, dist_css, "css/tailwind.css")

            src_css.parent.mkdir(parents=True, exist_ok=True)
            dist_css.parent.mkdir(parents=True, exist_ok=True)
            template.parent.mkdir(parents=True, exist_ok=True)

            src_css.write_text('@import "tailwindcss";\n')
            dist_css.write_text("built")
            template.write_text('<div class="text-brand-700"></div>\n')

            watched_files = _iter_tailwind_source_files(base_dir, entry)

            self.assertIn(src_css.resolve(), watched_files)
            self.assertIn(template.resolve(), watched_files)
            self.assertNotIn(dist_css.resolve(), watched_files)

    def test_tailwind_rebuilds_when_fingerprint_is_stale(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            base_dir = Path(tmp_dir)
            src_css = base_dir / "src" / "workspace" / "tailwind.src.css"
            dist_css = base_dir / "assets" / "css" / "tailwind.css"
            template = base_dir / "templates" / "base.html"
            entry = CSSEntry("tailwind", src_css, dist_css, "css/tailwind.css")

            src_css.parent.mkdir(parents=True, exist_ok=True)
            dist_css.parent.mkdir(parents=True, exist_ok=True)
            template.parent.mkdir(parents=True, exist_ok=True)

            src_css.write_text('@import "tailwindcss";\n')
            template.write_text('<div class="text-brand-700"></div>\n')
            dist_css.write_text("built")
            _write_source_fingerprint(base_dir, entry)
            template.write_text('<div class="text-brand-500"></div>\n')

            self.assertTrue(_should_rebuild_entry(base_dir, entry))


class BackofficeFlowTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.password = "testpass123"
        self.manager = user_model.objects.create_user(username="core_manager", password=self.password)
        EmployeeProfile.objects.create(user=self.manager, role=EmployeeProfile.Role.MANAGER)
        self.barista = user_model.objects.create_user(username="core_barista", password=self.password)
        EmployeeProfile.objects.create(user=self.barista, role=EmployeeProfile.Role.BARISTA)
        self.director = user_model.objects.create_user(username="core_director", password=self.password)
        EmployeeProfile.objects.create(user=self.director, role=EmployeeProfile.Role.DIRECTOR)

        category = MenuCategory.objects.create(name="Смузи")
        self.banana = Ingredient.objects.create(
            name="Банан",
            unit=Ingredient.Unit.GRAM,
            calories_per_100_units=Decimal("89.00"),
            min_stock_level=Decimal("100.00"),
        )
        self.yogurt = Ingredient.objects.create(
            name="Йогурт",
            unit=Ingredient.Unit.GRAM,
            calories_per_100_units=Decimal("59.00"),
            min_stock_level=Decimal("100.00"),
        )
        StockBatch.objects.create(
            ingredient=self.banana,
            quantity_received=Decimal("1000.00"),
            quantity_remaining=Decimal("1000.00"),
            expires_at=timezone.localdate() + timedelta(days=3),
        )
        StockBatch.objects.create(
            ingredient=self.yogurt,
            quantity_received=Decimal("1000.00"),
            quantity_remaining=Decimal("1000.00"),
            expires_at=timezone.localdate() + timedelta(days=3),
        )

        self.item = MenuItem.objects.create(
            category=category,
            name="Protein Smoothie",
            price=Decimal("310.00"),
            output_weight=Decimal("350.00"),
        )
        RecipeItem.objects.create(menu_item=self.item, ingredient=self.banana, quantity=Decimal("120.00"))
        RecipeItem.objects.create(menu_item=self.item, ingredient=self.yogurt, quantity=Decimal("150.00"))

    def _backoffice_ws_headers(self):
        cookie = self.client.cookies.get(settings.SESSION_COOKIE_NAME)
        headers = [
            (b"host", b"localhost"),
            (b"origin", b"http://localhost"),
        ]
        if cookie is not None:
            headers.append(
                (
                    b"cookie",
                    f"{settings.SESSION_COOKIE_NAME}={cookie.value}".encode(),
                )
            )
        return headers

    def _create_active_shift(self, *, started_at=None, opening_cash_amount=Decimal("1000.00")):
        shift = ShiftSession.objects.create(
            opened_by=self.manager,
            opened_by_name=self.manager.get_username(),
            opened_by_role="Менеджер",
            started_at=started_at or (timezone.now() - timedelta(hours=1)),
            opening_cash_amount=opening_cash_amount,
        )
        shift.assigned_staff.add(self.manager, self.barista)
        return shift

    def test_backoffice_pages_are_available(self):
        self.client.force_login(self.manager)

        self.assertEqual(self.client.get(reverse("backoffice")).status_code, 200)
        self.assertEqual(self.client.get(reverse("backoffice_menu")).status_code, 200)
        self.assertEqual(self.client.get(reverse("backoffice_inventory")).status_code, 200)
        self.assertEqual(self.client.get(reverse("backoffice_shift_open")).status_code, 200)
        self.assertEqual(self.client.get(reverse("backoffice_stocktake")).status_code, 200)
        self.assertEqual(self.client.get(reverse("backoffice_order_create")).status_code, 200)
        self.assertEqual(self.client.get(reverse("backoffice_kitchen")).status_code, 200)

    def test_backoffice_base_renders_global_alerts_panel(self):
        StockBatch.objects.create(
            ingredient=self.banana,
            quantity_received=Decimal("50.00"),
            quantity_remaining=Decimal("50.00"),
            expires_at=timezone.localdate() - timedelta(days=1),
        )

        self.client.force_login(self.manager)
        response = self.client.get(reverse("backoffice_inventory"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Системные уведомления")
        self.assertContains(response, "Есть просроченные партии")
        self.assertContains(response, "data-backoffice-alerts-root", html=False)

    def test_backoffice_alerts_are_filtered_by_role(self):
        banana_batch = self.banana.batches.first()
        banana_batch.quantity_remaining = Decimal("0.00")
        banana_batch.save(update_fields=["quantity_remaining"])
        self.yogurt.min_stock_level = Decimal("1200.00")
        self.yogurt.save(update_fields=["min_stock_level"])
        ShiftClosure.objects.create(
            shift_session=None,
            opened_by=self.manager,
            closed_by=self.director,
            opened_by_name=self.manager.get_username(),
            opened_by_role="Менеджер",
            closed_by_name=self.director.get_username(),
            closed_by_role="Директор",
            started_at=timezone.now() - timedelta(hours=6),
            closed_at=timezone.now() - timedelta(hours=1),
            opening_cash_amount=Decimal("500.00"),
            expected_cash_amount=Decimal("700.00"),
            actual_cash_amount=Decimal("650.00"),
            cash_variance_amount=Decimal("-50.00"),
            orders_count=2,
            paid_orders_count=2,
            revenue_total=Decimal("620.00"),
            average_check=Decimal("310.00"),
            cash_sales_total=Decimal("310.00"),
            cashless_sales_total=Decimal("310.00"),
            cash_refunds_total=Decimal("0.00"),
            cash_operations_total=Decimal("0.00"),
        )

        self.client.force_login(self.barista)
        response = self.client.get(reverse("backoffice_kitchen"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Критический остаток ингредиентов")
        self.assertNotContains(response, "Минимальные остатки требуют пополнения")
        self.assertNotContains(response, "Последние закрытия смен требуют проверки")

    def test_backoffice_menu_shows_stop_list_reason_for_expired_recipe_stock(self):
        expired_ingredient = Ingredient.objects.create(
            name="Манго",
            unit=Ingredient.Unit.GRAM,
            calories_per_100_units=Decimal("60.00"),
        )
        StockBatch.objects.create(
            ingredient=expired_ingredient,
            quantity_received=Decimal("250.00"),
            quantity_remaining=Decimal("250.00"),
            expires_at=timezone.localdate() - timedelta(days=1),
        )
        expired_item = MenuItem.objects.create(
            category=self.item.category,
            name="Recovery Mango",
            price=Decimal("345.00"),
            output_weight=Decimal("300.00"),
        )
        RecipeItem.objects.create(
            menu_item=expired_item,
            ingredient=expired_ingredient,
            quantity=Decimal("180.00"),
        )

        self.client.force_login(self.manager)
        response = self.client.get(reverse("backoffice_menu"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Карта меню и техкарты")
        self.assertContains(response, "Recovery Mango")
        self.assertContains(response, "только просроченные партии")

    def test_backoffice_menu_creates_new_ingredient(self):
        self.client.force_login(self.manager)

        response = self.client.post(
            reverse("backoffice_menu"),
            {
                "menu_action": "save_ingredient",
                "ingredient-name": "Семена чиа",
                "ingredient-unit": Ingredient.Unit.GRAM,
                "ingredient-preferred_supplier": "",
                "ingredient-calories_per_100_units": "486.00",
                "ingredient-proteins_per_100_units": "16.50",
                "ingredient-fats_per_100_units": "30.70",
                "ingredient-carbs_per_100_units": "42.10",
                "ingredient-min_stock_level": "40.00",
                "ingredient-shelf_life_days": "180",
                "ingredient-is_active": "on",
                "ingredient-notes": "Используется для боулов и пудингов.",
            },
        )

        self.assertEqual(response.status_code, 302)
        ingredient = Ingredient.objects.get(name="Семена чиа")
        self.assertIn(f"ingredient={ingredient.pk}", response.url)
        self.assertEqual(ingredient.min_stock_level, Decimal("40.00"))

    def test_backoffice_menu_creates_menu_item_and_recipe_row(self):
        berries = Ingredient.objects.create(
            name="Ягоды микс",
            unit=Ingredient.Unit.GRAM,
            calories_per_100_units=Decimal("57.00"),
        )
        StockBatch.objects.create(
            ingredient=berries,
            quantity_received=Decimal("500.00"),
            quantity_remaining=Decimal("500.00"),
            expires_at=timezone.localdate() + timedelta(days=2),
        )

        self.client.force_login(self.manager)
        create_item_response = self.client.post(
            reverse("backoffice_menu"),
            {
                "menu_action": "save_menu_item",
                "item-category": self.item.category.pk,
                "item-name": "Berry Smoothie",
                "item-description": "Смузи для утренней витрины.",
                "item-price": "335.00",
                "item-output_weight": "340.00",
                "item-preparation_time_minutes": "7",
                "item-sort_order": "30",
                "item-is_published": "on",
                "item-is_featured": "on",
            },
        )

        self.assertEqual(create_item_response.status_code, 302)
        menu_item = MenuItem.objects.get(name="Berry Smoothie")
        self.assertIn(f"item={menu_item.pk}", create_item_response.url)

        create_recipe_response = self.client.post(
            reverse("backoffice_menu"),
            {
                "menu_action": "save_recipe_item",
                "recipe-menu_item": menu_item.pk,
                "recipe-ingredient": berries.pk,
                "recipe-quantity": "90.00",
            },
        )

        self.assertEqual(create_recipe_response.status_code, 302)
        recipe_item = RecipeItem.objects.get(menu_item=menu_item, ingredient=berries)
        self.assertEqual(recipe_item.quantity, Decimal("90.00"))
        self.assertIn(f"recipe={recipe_item.pk}", create_recipe_response.url)

    def test_backoffice_menu_archives_category(self):
        self.client.force_login(self.manager)

        response = self.client.post(
            reverse("backoffice_menu"),
            {
                "menu_action": "archive_category",
                "category_id": self.item.category.pk,
            },
        )

        self.assertEqual(response.status_code, 302)
        self.item.category.refresh_from_db()
        self.assertFalse(self.item.category.is_active)

    def test_backoffice_menu_deletes_unused_menu_item(self):
        removable_item = MenuItem.objects.create(
            category=self.item.category,
            name="Temporary Smoothie",
            price=Decimal("200.00"),
            output_weight=Decimal("250.00"),
        )
        RecipeItem.objects.create(
            menu_item=removable_item,
            ingredient=self.banana,
            quantity=Decimal("50.00"),
        )

        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("backoffice_menu"),
            {
                "menu_action": "delete_menu_item",
                "item_id": removable_item.pk,
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(MenuItem.objects.filter(pk=removable_item.pk).exists())

    def test_backoffice_menu_blocks_deleting_used_ingredient(self):
        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("backoffice_menu"),
            {
                "menu_action": "delete_ingredient",
                "ingredient_id": self.banana.pk,
            },
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(Ingredient.objects.filter(pk=self.banana.pk).exists())
        self.assertContains(response, "Нельзя удалить ингредиент")

    def test_backoffice_menu_deletes_unused_ingredient(self):
        removable_ingredient = Ingredient.objects.create(
            name="Стевия",
            unit=Ingredient.Unit.GRAM,
            calories_per_100_units=Decimal("0.00"),
        )

        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("backoffice_menu"),
            {
                "menu_action": "delete_ingredient",
                "ingredient_id": removable_ingredient.pk,
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(Ingredient.objects.filter(pk=removable_ingredient.pk).exists())

    def test_backoffice_menu_exports_catalog_csv(self):
        self.client.force_login(self.manager)

        response = self.client.get(
            reverse("backoffice_menu"),
            {"export": "csv"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn("freshbalance-menu-catalog", response["Content-Disposition"])

        decoded = response.content.decode("utf-8-sig")
        rows = list(csv.reader(io.StringIO(decoded)))
        self.assertIn(["Категории"], rows)
        self.assertIn(["Позиции меню"], rows)
        self.assertIn(["Техкарты"], rows)
        self.assertIn(["Ингредиенты"], rows)
        self.assertIn("Protein Smoothie", decoded)
        self.assertIn("Банан", decoded)

    def test_backoffice_overview_shows_live_shift_cash_analytics(self):
        shift_session = ShiftSession.objects.create(
            opened_by=self.manager,
            opened_by_name=self.manager.username,
            opened_by_role="Менеджер",
            started_at=timezone.now() - timedelta(hours=3),
            opening_cash_amount=Decimal("1000.00"),
            assigned_staff_summary=[],
        )
        shift_session.assigned_staff.set([self.manager, self.barista])

        create_backoffice_order(
            {
                "customer_name": "Гость карта",
                "phone": "",
                "comment": "",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CARD,
            },
            [(self.item, 1)],
            actor=self.manager,
        )
        create_backoffice_order(
            {
                "customer_name": "Гость наличные",
                "phone": "",
                "comment": "",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CASH,
            },
            [(self.item, 2)],
            actor=self.manager,
        )
        refunded_order = create_backoffice_order(
            {
                "customer_name": "Гость возврат",
                "phone": "",
                "comment": "",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CASH,
            },
            [(self.item, 1)],
            actor=self.manager,
        )
        refunded_order.mark_as_refunded()
        ShiftCashOperation.objects.create(
            shift_session=shift_session,
            operation_type=ShiftCashOperation.OperationType.CASH_IN,
            amount=Decimal("100.00"),
            note="Размен",
            created_by=self.manager,
        )
        ShiftCashOperation.objects.create(
            shift_session=shift_session,
            operation_type=ShiftCashOperation.OperationType.EXPENSE,
            amount=Decimal("40.00"),
            note="Курьерские расходы",
            created_by=self.manager,
        )

        self.client.force_login(self.manager)
        response = self.client.get(reverse("backoffice"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Оперативная касса смены")
        analytics = response.context["active_shift_analytics"]
        self.assertEqual(analytics["shift_session"], shift_session)
        self.assertEqual(analytics["summary"]["opening_cash_amount"], Decimal("1000.00"))
        self.assertEqual(analytics["summary"]["cash_sales_total"], Decimal("620.00"))
        self.assertEqual(analytics["summary"]["cashless_sales_total"], Decimal("310.00"))
        self.assertEqual(analytics["summary"]["cash_refunds_total"], Decimal("310.00"))
        self.assertEqual(analytics["summary"]["cash_operations_total"], Decimal("60.00"))
        self.assertEqual(analytics["summary"]["expected_cash_amount"], Decimal("1370.00"))

        payment_summary = {
            row["payment_method"]: row
            for row in analytics["payment_method_summary"]
        }
        self.assertEqual(payment_summary[CustomerOrder.PaymentMethod.CASH]["net_total"], "310.00")
        self.assertEqual(payment_summary[CustomerOrder.PaymentMethod.CARD]["paid_total"], "310.00")

        cash_operations = {
            row["operation_type"]: row
            for row in analytics["cash_operation_summary"]
        }
        self.assertEqual(
            cash_operations[ShiftCashOperation.OperationType.CASH_IN]["delta_total"],
            "100.00",
        )
        self.assertEqual(
            cash_operations[ShiftCashOperation.OperationType.EXPENSE]["delta_total"],
            "-40.00",
        )
        self.assertEqual(len(analytics["recent_cash_operations"]), 2)
        self.assertContains(response, "Курьерские расходы")

    def test_stock_receipt_creates_new_batch(self):
        self.client.force_login(self.manager)

        response = self.client.post(
            reverse("backoffice_inventory"),
            {
                "inventory_action": "receipt",
                "receipt-ingredient": self.banana.pk,
                "receipt-batch_code": "BAN-NEW-1",
                "receipt-supplier": "Fresh Supplier",
                "receipt-quantity_received": "250.00",
                "receipt-expires_at": (timezone.localdate() + timedelta(days=5)).isoformat(),
                "receipt-notes": "Доставка утренней смены",
            },
        )

        self.assertEqual(response.status_code, 302)
        batch = StockBatch.objects.get(batch_code="BAN-NEW-1")
        self.assertEqual(batch.quantity_remaining, Decimal("250.00"))
        self.assertTrue(
            StockMovement.objects.filter(
                ingredient=self.banana,
                batch=batch,
                movement_type=StockMovement.MovementType.RECEIPT,
            ).exists()
        )
        self.assertTrue(
            ActionLog.objects.filter(
                action_type=ActionLog.ActionType.STOCK_RECEIPT,
                target_id=batch.pk,
            ).exists()
        )

    def test_manual_writeoff_creates_reasoned_stock_movement(self):
        self.client.force_login(self.manager)

        response = self.client.post(
            reverse("backoffice_inventory"),
            {
                "inventory_action": "writeoff",
                "writeoff-ingredient": self.banana.pk,
                "writeoff-quantity": "50.00",
                "writeoff-reason": StockMovement.MovementType.SPOILAGE,
                "writeoff-note": "Повреждение упаковки",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(Ingredient.objects.get(pk=self.banana.pk).available_quantity, Decimal("950.00"))
        self.assertTrue(
            StockMovement.objects.filter(
                ingredient=self.banana,
                movement_type=StockMovement.MovementType.SPOILAGE,
                note="Повреждение упаковки",
            ).exists()
        )
        self.assertTrue(
            ActionLog.objects.filter(action_type=ActionLog.ActionType.STOCK_WRITEOFF).exists()
        )

    def test_backoffice_inventory_exports_snapshot_xlsx(self):
        self.client.force_login(self.manager)

        response = self.client.get(
            reverse("backoffice_inventory"),
            {"export": "xlsx"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["Content-Type"],
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        self.assertIn("freshbalance-inventory-snapshot", response["Content-Disposition"])

        workbook = load_workbook(io.BytesIO(response.content))
        self.assertEqual(workbook.sheetnames[:3], ["Остатки", "Дефицит", "Партии"])
        stock_sheet = workbook["Остатки"]
        self.assertEqual(stock_sheet["A1"].value, "Остатки")
        self.assertEqual(stock_sheet["A4"].value, "Банан")
        self.assertEqual(stock_sheet["D4"].value, 1000)
        batch_sheet = workbook["Партии"]
        self.assertEqual(batch_sheet["A1"].value, "Партии")
        self.assertEqual(batch_sheet["A4"].value, "Банан")

    def test_backoffice_inventory_live_endpoint_returns_fragments(self):
        self.client.force_login(self.manager)
        response = self.client.get(reverse("backoffice_inventory_live"))

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertIn("metrics", payload["fragments"])
        self.assertIn("status_panels", payload["fragments"])
        self.assertIn("bottom_panels", payload["fragments"])
        self.assertIn("Ингредиенты", payload["fragments"]["metrics"])
        self.assertIn("Минимальные остатки", payload["fragments"]["status_panels"])
        self.assertIn("Последние движения склада", payload["fragments"]["bottom_panels"])

    def test_backoffice_order_creation_consumes_stock(self):
        self.client.force_login(self.manager)

        response = self.client.post(
            reverse("backoffice_order_create"),
            {
                "customer_name": "Стол 3",
                "phone": "",
                "comment": "Без крышки",
                "mark_as_paid": "on",
                "payment_method": CustomerOrder.PaymentMethod.CASH,
                f"item_{self.item.pk}": "2",
            },
        )

        self.assertEqual(response.status_code, 302)
        order = CustomerOrder.objects.get()
        self.assertEqual(order.source, CustomerOrder.Source.BACKOFFICE)
        self.assertEqual(order.created_by, self.manager)
        self.assertEqual(order.status, CustomerOrder.Status.PAID)
        self.assertEqual(order.payment_method, CustomerOrder.PaymentMethod.CASH)
        self.assertEqual(order.total_amount, Decimal("620.00"))
        self.assertTrue(
            OrderPayment.objects.filter(
                order=order,
                operation_type=OrderPayment.OperationType.CHARGE,
                payment_method=CustomerOrder.PaymentMethod.CASH,
                status=OrderPayment.Status.CAPTURED,
            ).exists()
        )
        self.assertEqual(Ingredient.objects.get(pk=self.banana.pk).available_quantity, Decimal("760.00"))
        self.assertTrue(
            StockMovement.objects.filter(
                order=order,
                movement_type=StockMovement.MovementType.PRODUCTION,
            ).exists()
        )
        self.assertTrue(
            ActionLog.objects.filter(
                action_type=ActionLog.ActionType.ORDER_CREATED,
                target_id=order.pk,
            ).exists()
        )

    def test_backoffice_order_create_exports_csv(self):
        order = create_backoffice_order(
            {
                "customer_name": "Стол 5",
                "phone": "",
                "comment": "Без сахара",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CARD,
            },
            [(self.item, 1)],
            actor=self.manager,
        )

        self.client.force_login(self.manager)
        response = self.client.get(
            reverse("backoffice_order_create"),
            {"export": "csv"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        content = response.content.decode("utf-8-sig")
        self.assertIn("Сводка", content)
        self.assertIn("Меню", content)
        self.assertIn("Protein Smoothie", content)
        self.assertIn(order.order_number, content)

    def test_backoffice_order_create_live_endpoint_returns_fragments(self):
        order = create_backoffice_order(
            {
                "customer_name": "Стол live",
                "phone": "",
                "comment": "Без льда",
                "mark_as_paid": False,
                "payment_method": "",
            },
            [(self.item, 1)],
            actor=self.manager,
        )

        self.client.force_login(self.manager)
        response = self.client.get(
            reverse("backoffice_order_create_live"),
            {"order": order.order_number},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertIn("metrics", payload["fragments"])
        self.assertIn("success_order", payload["fragments"])
        self.assertIn("recent_orders", payload["fragments"])
        self.assertIn(order.order_number, payload["fragments"]["success_order"])
        self.assertIn("Последние заказы", payload["fragments"]["recent_orders"])
        self.assertIn("Доступно позиций", payload["fragments"]["metrics"])

    def test_backoffice_overview_live_endpoint_returns_fragments(self):
        shift = self._create_active_shift()
        create_backoffice_order(
            {
                "customer_name": "Обзор live",
                "phone": "",
                "comment": "Без сахара",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CARD,
            },
            [(self.item, 1)],
            actor=self.manager,
        )
        ShiftCashOperation.objects.create(
            shift_session=shift,
            operation_type=ShiftCashOperation.OperationType.CASH_IN,
            amount=Decimal("150.00"),
            created_by=self.manager,
            note="Размен",
        )

        self.client.force_login(self.manager)
        response = self.client.get(reverse("backoffice_live"))

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertIn("Категории", payload["fragments"]["metrics"])
        self.assertIn(shift.number, payload["fragments"]["current_shift"])
        self.assertIn("Оперативная касса смены", payload["fragments"]["cash_analytics"])
        self.assertIn("Обзор live", payload["fragments"]["side_panels"])
        self.assertIn("Журнал действий сотрудников", payload["fragments"]["bottom_panels"])

    def test_backoffice_pending_order_payment_creates_payment_record(self):
        order = create_backoffice_order(
            {
                "customer_name": "Стол 9",
                "phone": "",
                "comment": "",
                "mark_as_paid": False,
                "payment_method": "",
            },
            [(self.item, 1)],
            actor=self.manager,
        )

        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("backoffice_order_payment", args=[order.pk]),
            {
                "next": reverse("backoffice_order_create"),
                "payment_method": CustomerOrder.PaymentMethod.CARD,
                "outcome": OrderPayment.Status.CAPTURED,
                "external_reference": "slip-2048",
            },
        )

        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        payment = OrderPayment.objects.get(order=order)
        self.assertEqual(order.payment_status, CustomerOrder.PaymentStatus.PAID)
        self.assertEqual(order.payment_method, CustomerOrder.PaymentMethod.CARD)
        self.assertEqual(payment.operation_type, OrderPayment.OperationType.CHARGE)
        self.assertEqual(payment.status, OrderPayment.Status.CAPTURED)
        self.assertEqual(payment.external_reference, "slip-2048")
        self.assertTrue(
            ActionLog.objects.filter(
                action_type=ActionLog.ActionType.ORDER_PAYMENT_CAPTURED,
                target_id=payment.pk,
            ).exists()
        )

    def test_backoffice_failed_order_payment_keeps_order_pending(self):
        order = create_backoffice_order(
            {
                "customer_name": "Стол 10",
                "phone": "",
                "comment": "",
                "mark_as_paid": False,
                "payment_method": "",
            },
            [(self.item, 1)],
            actor=self.manager,
        )

        self.client.force_login(self.barista)
        response = self.client.post(
            reverse("backoffice_order_payment", args=[order.pk]),
            {
                "next": reverse("backoffice_kitchen"),
                "payment_method": CustomerOrder.PaymentMethod.SBP,
                "outcome": OrderPayment.Status.DECLINED,
                "external_reference": "sbp-qr-77",
            },
        )

        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        payment = OrderPayment.objects.get(order=order)
        self.assertEqual(order.payment_status, CustomerOrder.PaymentStatus.PENDING)
        self.assertEqual(order.payment_method, "")
        self.assertEqual(payment.operation_type, OrderPayment.OperationType.CHARGE)
        self.assertEqual(payment.status, OrderPayment.Status.DECLINED)
        self.assertTrue(
            ActionLog.objects.filter(
                action_type=ActionLog.ActionType.ORDER_PAYMENT_FAILED,
                target_id=payment.pk,
            ).exists()
        )

    def test_backoffice_partial_payment_keeps_order_pending_and_shows_remaining_amount(self):
        order = create_backoffice_order(
            {
                "customer_name": "Стол 10А",
                "phone": "",
                "comment": "",
                "mark_as_paid": False,
                "payment_method": "",
            },
            [(self.item, 2)],
            actor=self.manager,
        )

        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("backoffice_order_payment", args=[order.pk]),
            {
                "next": reverse("backoffice_order_create"),
                "payment_method": CustomerOrder.PaymentMethod.CARD,
                "amount": "200.00",
                "outcome": OrderPayment.Status.CAPTURED,
                "external_reference": "split-200",
            },
        )

        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        payment = OrderPayment.objects.get(order=order, operation_type=OrderPayment.OperationType.CHARGE)
        self.assertEqual(order.payment_status, CustomerOrder.PaymentStatus.PENDING)
        self.assertEqual(order.payment_method, CustomerOrder.PaymentMethod.CARD)
        self.assertIsNone(order.paid_at)
        self.assertEqual(payment.amount, Decimal("200.00"))

        page = self.client.get(reverse("backoffice_order_create"), {"order": order.order_number})
        self.assertContains(page, "Внесено 200.00 ₽, осталось 420.00 ₽")
        self.assertContains(page, "200.00 ₽")

    def test_backoffice_split_payment_with_multiple_methods_marks_order_paid(self):
        order = create_backoffice_order(
            {
                "customer_name": "Стол 10Б",
                "phone": "",
                "comment": "",
                "mark_as_paid": False,
                "payment_method": "",
            },
            [(self.item, 2)],
            actor=self.manager,
        )

        self.client.force_login(self.manager)
        self.client.post(
            reverse("backoffice_order_payment", args=[order.pk]),
            {
                "next": reverse("backoffice_order_create"),
                "payment_method": CustomerOrder.PaymentMethod.CASH,
                "amount": "200.00",
                "outcome": OrderPayment.Status.CAPTURED,
                "external_reference": "cash-split-200",
            },
        )
        response = self.client.post(
            reverse("backoffice_order_payment", args=[order.pk]),
            {
                "next": reverse("backoffice_order_create"),
                "payment_method": CustomerOrder.PaymentMethod.CARD,
                "amount": "420.00",
                "outcome": OrderPayment.Status.CAPTURED,
                "external_reference": "card-split-420",
            },
        )

        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.payment_status, CustomerOrder.PaymentStatus.PAID)
        self.assertEqual(order.status, CustomerOrder.Status.PAID)
        self.assertEqual(order.payment_method, CustomerOrder.PaymentMethod.MIXED)
        self.assertEqual(
            OrderPayment.objects.filter(
                order=order,
                operation_type=OrderPayment.OperationType.CHARGE,
                status=OrderPayment.Status.CAPTURED,
            ).count(),
            2,
        )

        page = self.client.get(reverse("backoffice_order_create"), {"order": order.order_number})
        self.assertContains(page, "Смешанная")
        self.assertContains(page, "несколькими платежами")

    def test_backoffice_cancel_pending_order_restores_stock(self):
        order = create_backoffice_order(
            {
                "customer_name": "Стол 11",
                "phone": "",
                "comment": "Отмена до оплаты",
                "mark_as_paid": False,
                "payment_method": "",
            },
            [(self.item, 1)],
            actor=self.manager,
        )

        self.assertEqual(Ingredient.objects.get(pk=self.banana.pk).available_quantity, Decimal("880.00"))
        self.assertEqual(Ingredient.objects.get(pk=self.yogurt.pk).available_quantity, Decimal("850.00"))

        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("backoffice_order_cancel", args=[order.pk]),
            {
                "next": reverse("backoffice_order_create"),
            },
        )

        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        order_item = order.items.get()
        self.assertEqual(order.status, CustomerOrder.Status.CANCELLED)
        self.assertEqual(order.payment_status, CustomerOrder.PaymentStatus.PENDING)
        self.assertEqual(order.total_amount, Decimal("0.00"))
        self.assertEqual(order_item.cancelled_quantity, 1)
        self.assertEqual(order_item.active_quantity, 0)
        self.assertEqual(Ingredient.objects.get(pk=self.banana.pk).available_quantity, Decimal("1000.00"))
        self.assertEqual(Ingredient.objects.get(pk=self.yogurt.pk).available_quantity, Decimal("1000.00"))
        self.assertEqual(
            order.stock_movements.filter(movement_type=StockMovement.MovementType.ORDER_RETURN).count(),
            2,
        )
        self.assertFalse(
            OrderPayment.objects.filter(
                order=order,
                operation_type=OrderPayment.OperationType.REFUND,
            ).exists()
        )
        self.assertTrue(
            ActionLog.objects.filter(
                action_type=ActionLog.ActionType.ORDER_CANCELLED,
                target_id=order.pk,
            ).exists()
        )

    def test_backoffice_cancel_paid_order_auto_refunds_and_restores_stock(self):
        order = create_backoffice_order(
            {
                "customer_name": "Стол 13",
                "phone": "",
                "comment": "Отмена после оплаты",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CARD,
            },
            [(self.item, 1)],
            actor=self.manager,
        )

        self.assertEqual(Ingredient.objects.get(pk=self.banana.pk).available_quantity, Decimal("880.00"))
        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("backoffice_order_cancel", args=[order.pk]),
            {
                "next": reverse("backoffice_order_create"),
            },
        )

        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        order_item = order.items.get()
        self.assertEqual(order.status, CustomerOrder.Status.CANCELLED)
        self.assertEqual(order.payment_status, CustomerOrder.PaymentStatus.REFUNDED)
        self.assertEqual(order.total_amount, Decimal("0.00"))
        self.assertEqual(order_item.cancelled_quantity, 1)
        self.assertEqual(order_item.active_quantity, 0)
        self.assertEqual(Ingredient.objects.get(pk=self.banana.pk).available_quantity, Decimal("1000.00"))
        self.assertEqual(
            order.stock_movements.filter(movement_type=StockMovement.MovementType.ORDER_RETURN).count(),
            2,
        )
        refund = OrderPayment.objects.get(
            order=order,
            operation_type=OrderPayment.OperationType.REFUND,
        )
        self.assertEqual(refund.status, OrderPayment.Status.CAPTURED)
        self.assertTrue(
            ActionLog.objects.filter(
                action_type=ActionLog.ActionType.ORDER_CANCELLED,
                target_id=order.pk,
            ).exists()
        )

    def test_backoffice_paid_order_refund_creates_refund_operation(self):
        order = create_backoffice_order(
            {
                "customer_name": "Стол 12",
                "phone": "",
                "comment": "",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CASH,
            },
            [(self.item, 1)],
            actor=self.manager,
        )

        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("backoffice_order_refund", args=[order.pk]),
            {
                "next": reverse("backoffice_order_create"),
                "external_reference": "refund-slip-12",
            },
        )

        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        refund = OrderPayment.objects.get(
            order=order,
            operation_type=OrderPayment.OperationType.REFUND,
        )
        self.assertEqual(order.payment_status, CustomerOrder.PaymentStatus.REFUNDED)
        self.assertEqual(order.status, CustomerOrder.Status.CANCELLED)
        self.assertEqual(order.total_amount, Decimal("0.00"))
        self.assertEqual(order.items.get().refunded_quantity, 1)
        self.assertEqual(refund.status, OrderPayment.Status.CAPTURED)
        self.assertEqual(refund.payment_method, CustomerOrder.PaymentMethod.CASH)
        self.assertEqual(refund.external_reference, "refund-slip-12")
        self.assertTrue(
            ActionLog.objects.filter(
                action_type=ActionLog.ActionType.ORDER_REFUND_CAPTURED,
                target_id=refund.pk,
            ).exists()
        )

    def test_backoffice_partial_cancel_pending_order_item_restores_only_selected_quantity(self):
        order = create_backoffice_order(
            {
                "customer_name": "Стол 21",
                "phone": "",
                "comment": "Убрали одну порцию",
                "mark_as_paid": False,
                "payment_method": "",
            },
            [(self.item, 2)],
            actor=self.manager,
        )
        order_item = order.items.get()

        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("backoffice_order_item_cancel", args=[order_item.pk]),
            {
                "next": reverse("backoffice_order_create"),
                "quantity": "1",
                "note": "Гость передумал по одной позиции",
            },
        )

        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        order_item.refresh_from_db()
        self.assertEqual(order.status, CustomerOrder.Status.NEW)
        self.assertEqual(order.payment_status, CustomerOrder.PaymentStatus.PENDING)
        self.assertEqual(order.total_amount, Decimal("310.00"))
        self.assertEqual(order_item.quantity, 2)
        self.assertEqual(order_item.cancelled_quantity, 1)
        self.assertEqual(order_item.active_quantity, 1)
        self.assertEqual(order_item.line_total, Decimal("310.00"))
        self.assertEqual(Ingredient.objects.get(pk=self.banana.pk).available_quantity, Decimal("880.00"))
        self.assertEqual(Ingredient.objects.get(pk=self.yogurt.pk).available_quantity, Decimal("850.00"))
        self.assertEqual(
            order.stock_movements.filter(
                movement_type=StockMovement.MovementType.ORDER_RETURN,
                order_item=order_item,
            ).count(),
            2,
        )
        self.assertFalse(
            OrderPayment.objects.filter(
                order=order,
                operation_type=OrderPayment.OperationType.REFUND,
            ).exists()
        )

    def test_backoffice_partial_cancel_paid_order_item_creates_partial_refund(self):
        order = create_backoffice_order(
            {
                "customer_name": "Стол 22",
                "phone": "",
                "comment": "Убрали одну порцию после оплаты",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CARD,
            },
            [(self.item, 2)],
            actor=self.manager,
        )
        order_item = order.items.get()

        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("backoffice_order_item_cancel", args=[order_item.pk]),
            {
                "next": reverse("backoffice_order_create"),
                "quantity": "1",
            },
        )

        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        order_item.refresh_from_db()
        refund = OrderPayment.objects.get(
            order=order,
            operation_type=OrderPayment.OperationType.REFUND,
        )
        self.assertEqual(order.status, CustomerOrder.Status.PAID)
        self.assertEqual(order.payment_status, CustomerOrder.PaymentStatus.PAID)
        self.assertEqual(order.total_amount, Decimal("310.00"))
        self.assertEqual(order_item.cancelled_quantity, 1)
        self.assertEqual(order_item.active_quantity, 1)
        self.assertEqual(refund.amount, Decimal("310.00"))
        self.assertEqual(Ingredient.objects.get(pk=self.banana.pk).available_quantity, Decimal("880.00"))
        self.assertTrue(
            ActionLog.objects.filter(
                action_type=ActionLog.ActionType.ORDER_ITEM_CANCELLED,
                target_id=order.pk,
            ).exists()
        )

    def test_backoffice_partial_cancel_after_partial_payment_refunds_only_overpayment(self):
        order = create_backoffice_order(
            {
                "customer_name": "Стол 22А",
                "phone": "",
                "comment": "Сначала внесли часть суммы",
                "mark_as_paid": False,
                "payment_method": "",
            },
            [(self.item, 2)],
            actor=self.manager,
        )
        order_item = order.items.get()

        self.client.force_login(self.manager)
        self.client.post(
            reverse("backoffice_order_payment", args=[order.pk]),
            {
                "next": reverse("backoffice_order_create"),
                "payment_method": CustomerOrder.PaymentMethod.CASH,
                "amount": "400.00",
                "outcome": OrderPayment.Status.CAPTURED,
            },
        )
        response = self.client.post(
            reverse("backoffice_order_item_cancel", args=[order_item.pk]),
            {
                "next": reverse("backoffice_order_create"),
                "quantity": "1",
            },
        )

        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        order_item.refresh_from_db()
        refund = OrderPayment.objects.get(
            order=order,
            operation_type=OrderPayment.OperationType.REFUND,
        )
        self.assertEqual(order.status, CustomerOrder.Status.PAID)
        self.assertEqual(order.payment_status, CustomerOrder.PaymentStatus.PAID)
        self.assertEqual(order.payment_method, CustomerOrder.PaymentMethod.CASH)
        self.assertEqual(order.total_amount, Decimal("310.00"))
        self.assertEqual(order_item.cancelled_quantity, 1)
        self.assertEqual(order_item.active_quantity, 1)
        self.assertEqual(refund.amount, Decimal("90.00"))
        self.assertEqual(Ingredient.objects.get(pk=self.banana.pk).available_quantity, Decimal("880.00"))
        self.assertEqual(Ingredient.objects.get(pk=self.yogurt.pk).available_quantity, Decimal("850.00"))

    def test_backoffice_cancel_partially_paid_order_refunds_only_collected_amount(self):
        order = create_backoffice_order(
            {
                "customer_name": "Стол 22Б",
                "phone": "",
                "comment": "Полная отмена после частичной оплаты",
                "mark_as_paid": False,
                "payment_method": "",
            },
            [(self.item, 2)],
            actor=self.manager,
        )

        self.client.force_login(self.manager)
        self.client.post(
            reverse("backoffice_order_payment", args=[order.pk]),
            {
                "next": reverse("backoffice_order_create"),
                "payment_method": CustomerOrder.PaymentMethod.SBP,
                "amount": "200.00",
                "outcome": OrderPayment.Status.CAPTURED,
            },
        )
        response = self.client.post(
            reverse("backoffice_order_cancel", args=[order.pk]),
            {
                "next": reverse("backoffice_order_create"),
            },
        )

        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        refund = OrderPayment.objects.get(
            order=order,
            operation_type=OrderPayment.OperationType.REFUND,
        )
        self.assertEqual(order.status, CustomerOrder.Status.CANCELLED)
        self.assertEqual(order.payment_status, CustomerOrder.PaymentStatus.REFUNDED)
        self.assertEqual(order.total_amount, Decimal("0.00"))
        self.assertEqual(refund.amount, Decimal("200.00"))

    def test_backoffice_partial_refund_paid_order_item_does_not_restore_stock(self):
        order = create_backoffice_order(
            {
                "customer_name": "Стол 23",
                "phone": "",
                "comment": "Возврат одной позиции после выдачи",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CASH,
            },
            [(self.item, 2)],
            actor=self.manager,
        )
        order_item = order.items.get()
        transition_order_status(order, CustomerOrder.Status.PREPARING, actor=self.barista)
        transition_order_status(order, CustomerOrder.Status.READY, actor=self.barista)
        transition_order_status(order, CustomerOrder.Status.COMPLETED, actor=self.barista)

        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("backoffice_order_item_refund", args=[order_item.pk]),
            {
                "next": reverse("backoffice_order_create"),
                "quantity": "1",
                "external_reference": "refund-item-23",
            },
        )

        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        order_item.refresh_from_db()
        refund = OrderPayment.objects.get(
            order=order,
            operation_type=OrderPayment.OperationType.REFUND,
        )
        self.assertEqual(order.status, CustomerOrder.Status.COMPLETED)
        self.assertEqual(order.payment_status, CustomerOrder.PaymentStatus.PAID)
        self.assertEqual(order.total_amount, Decimal("310.00"))
        self.assertEqual(order_item.refunded_quantity, 1)
        self.assertEqual(order_item.active_quantity, 1)
        self.assertEqual(refund.amount, Decimal("310.00"))
        self.assertEqual(refund.external_reference, "refund-item-23")
        self.assertEqual(Ingredient.objects.get(pk=self.banana.pk).available_quantity, Decimal("760.00"))
        self.assertFalse(
            order.stock_movements.filter(
                movement_type=StockMovement.MovementType.ORDER_RETURN,
                order_item=order_item,
            ).exists()
        )
        self.assertTrue(
            ActionLog.objects.filter(
                action_type=ActionLog.ActionType.ORDER_ITEM_REFUNDED,
                target_id=order.pk,
            ).exists()
        )

    def test_backoffice_order_print_page_renders_order_details(self):
        order = create_backoffice_order(
            {
                "customer_name": "Стол 8",
                "phone": "+7 900 000-00-08",
                "comment": "Без сахара",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CARD,
            },
            [(self.item, 2)],
            actor=self.manager,
        )

        self.client.force_login(self.manager)
        response = self.client.get(reverse("backoffice_order_print", args=[order.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, order.order_number)
        self.assertContains(response, "Печатная форма заказа")
        self.assertContains(response, "Protein Smoothie")
        self.assertContains(response, "Без сахара")
        self.assertContains(response, "Платежные операции")
        self.assertContains(response, OrderPayment.objects.get(order=order).number)

    def test_backoffice_payment_receipt_page_renders_payment_and_refund_receipts(self):
        order = create_backoffice_order(
            {
                "customer_name": "Стол 14",
                "phone": "+7 900 000-00-14",
                "comment": "Упаковать отдельно",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CARD,
            },
            [(self.item, 1)],
            actor=self.manager,
        )
        charge = OrderPayment.objects.get(
            order=order,
            operation_type=OrderPayment.OperationType.CHARGE,
        )
        refund = process_order_refund(order, actor=self.manager, external_reference="refund-14")

        self.client.force_login(self.manager)
        charge_response = self.client.get(reverse("backoffice_payment_receipt", args=[charge.pk]))
        refund_response = self.client.get(reverse("backoffice_payment_receipt", args=[refund.pk]))

        self.assertEqual(charge_response.status_code, 200)
        self.assertContains(charge_response, "Чек оплаты")
        self.assertContains(charge_response, charge.number)
        self.assertContains(charge_response, "Форма заказа")

        self.assertEqual(refund_response.status_code, 200)
        self.assertContains(refund_response, "Чек возврата")
        self.assertContains(refund_response, refund.number)
        self.assertContains(refund_response, "refund-14")
        self.assertContains(refund_response, "-310")

    def test_kitchen_status_transition_moves_order_forward(self):
        order = CustomerOrder.objects.create(
            customer_name="Гость",
            phone="",
            comment="",
            source=CustomerOrder.Source.BACKOFFICE,
            status=CustomerOrder.Status.PAID,
            payment_status=CustomerOrder.PaymentStatus.PAID,
            total_amount=Decimal("310.00"),
        )
        order.items.create(
            menu_item=self.item,
            menu_item_name=self.item.name,
            quantity=1,
            unit_price=self.item.price,
        )

        self.client.force_login(self.barista)
        response = self.client.post(
            reverse("backoffice_order_status", args=[order.pk]),
            {"status": CustomerOrder.Status.PREPARING},
        )

        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.status, CustomerOrder.Status.PREPARING)
        self.assertEqual(order.kitchen_actor, self.barista)
        self.assertTrue(
            ActionLog.objects.filter(
                action_type=ActionLog.ActionType.ORDER_STATUS_CHANGED,
                target_id=order.pk,
            ).exists()
        )

    def test_backoffice_kitchen_exports_xlsx(self):
        active_order = create_backoffice_order(
            {
                "customer_name": "Активный гость",
                "phone": "",
                "comment": "Без крышки",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CARD,
            },
            [(self.item, 1)],
            actor=self.manager,
        )
        completed_order = create_backoffice_order(
            {
                "customer_name": "Выданный гость",
                "phone": "",
                "comment": "",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CASH,
            },
            [(self.item, 1)],
            actor=self.manager,
        )
        transition_order_status(completed_order, CustomerOrder.Status.PREPARING, actor=self.barista)
        transition_order_status(completed_order, CustomerOrder.Status.READY, actor=self.barista)
        transition_order_status(completed_order, CustomerOrder.Status.COMPLETED, actor=self.barista)

        self.client.force_login(self.barista)
        response = self.client.get(
            reverse("backoffice_kitchen"),
            {"export": "xlsx"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["Content-Type"],
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        workbook = load_workbook(io.BytesIO(response.content))
        self.assertEqual(workbook.sheetnames[:3], ["Сводка", "Активная очередь", "Позиции в работе"])
        summary_sheet = workbook["Сводка"]
        self.assertEqual(summary_sheet["A4"].value, "Активных заказов")
        self.assertEqual(summary_sheet["B4"].value, 1)
        active_sheet = workbook["Активная очередь"]
        self.assertEqual(active_sheet["A4"].value, active_order.order_number)
        completed_sheet = workbook["Завершенные"]
        self.assertEqual(completed_sheet["A4"].value, completed_order.order_number)

    def test_backoffice_kitchen_live_endpoint_returns_fragments(self):
        active_order = create_backoffice_order(
            {
                "customer_name": "Активный live",
                "phone": "",
                "comment": "Без крышки",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CARD,
            },
            [(self.item, 1)],
            actor=self.manager,
        )
        completed_order = create_backoffice_order(
            {
                "customer_name": "Выданный live",
                "phone": "",
                "comment": "",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CASH,
            },
            [(self.item, 1)],
            actor=self.manager,
        )
        transition_order_status(completed_order, CustomerOrder.Status.PREPARING, actor=self.barista)
        transition_order_status(completed_order, CustomerOrder.Status.READY, actor=self.barista)
        transition_order_status(completed_order, CustomerOrder.Status.COMPLETED, actor=self.barista)

        self.client.force_login(self.barista)
        response = self.client.get(reverse("backoffice_kitchen_live"))

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertIn(active_order.order_number, payload["fragments"]["active_orders"])
        self.assertIn(completed_order.order_number, payload["fragments"]["completed_orders"])
        self.assertIn("Активные заказы", payload["fragments"]["metrics"])

    def test_backoffice_shift_open_live_endpoint_returns_fragments(self):
        shift = self._create_active_shift()
        ShiftCashOperation.objects.create(
            shift_session=shift,
            operation_type=ShiftCashOperation.OperationType.CASH_OUT,
            amount=Decimal("90.00"),
            created_by=self.manager,
            note="Размен на бар",
        )

        self.client.force_login(self.manager)
        response = self.client.get(
            reverse("backoffice_shift_open_live"),
            {"shift": shift.number},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertIn("Активных смен", payload["fragments"]["metrics"])
        self.assertIn(shift.number, payload["fragments"]["success_shift"])
        self.assertIn("Сейчас в работе", payload["fragments"]["active_shifts"])
        self.assertIn("Последние открытия смен", payload["fragments"]["side_panels"])

    def test_backoffice_shift_close_live_endpoint_returns_fragments(self):
        shift = self._create_active_shift(started_at=timezone.now() - timedelta(hours=2))
        create_backoffice_order(
            {
                "customer_name": "Смена close",
                "phone": "",
                "comment": "",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CASH,
            },
            [(self.item, 1)],
            actor=self.manager,
        )
        closure = ShiftClosure.objects.create(
            shift_session=None,
            opened_by=self.manager,
            closed_by=self.director,
            opened_by_name=self.manager.get_username(),
            opened_by_role="Менеджер",
            closed_by_name=self.director.get_username(),
            closed_by_role="Директор",
            started_at=shift.started_at,
            closed_at=timezone.now() - timedelta(minutes=10),
            opening_cash_amount=Decimal("500.00"),
            expected_cash_amount=Decimal("710.00"),
            actual_cash_amount=Decimal("700.00"),
            cash_variance_amount=Decimal("-10.00"),
            orders_count=1,
            paid_orders_count=1,
            revenue_total=Decimal("310.00"),
            average_check=Decimal("310.00"),
            cash_sales_total=Decimal("310.00"),
            cashless_sales_total=Decimal("0.00"),
            cash_refunds_total=Decimal("0.00"),
            cash_operations_total=Decimal("0.00"),
        )

        self.client.force_login(self.manager)
        response = self.client.get(
            reverse("backoffice_shift_close_live"),
            {"closure": closure.number},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertIn("Выручка", payload["fragments"]["preview_metrics"])
        self.assertIn(closure.number, payload["fragments"]["success_closure"])
        self.assertIn("Preview закрытия", payload["fragments"]["preview_snapshot"])
        self.assertIn(shift.number, payload["fragments"]["side_panels"])

    def test_backoffice_kitchen_ticket_page_renders_order_ticket(self):
        order = create_backoffice_order(
            {
                "customer_name": "Гость кухни",
                "phone": "",
                "comment": "Без крышки",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CASH,
            },
            [(self.item, 1)],
            actor=self.manager,
        )
        transition_order_status(order, CustomerOrder.Status.PREPARING, actor=self.barista)

        self.client.force_login(self.barista)
        response = self.client.get(reverse("backoffice_kitchen_ticket", args=[order.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Кухонный талон")
        self.assertContains(response, order.order_number)
        self.assertContains(response, "Protein Smoothie")
        self.assertContains(response, "Без крышки")

    def test_backoffice_orders_websocket_receives_refresh_signal(self):
        order = create_backoffice_order(
            {
                "customer_name": "Стол socket",
                "phone": "",
                "comment": "",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CARD,
            },
            [(self.item, 1)],
            actor=self.manager,
        )

        self.client.force_login(self.manager)
        communicator = WebsocketCommunicator(
            application,
            "/ws/backoffice/orders/",
            headers=self._backoffice_ws_headers(),
        )

        async def scenario():
            connected, _ = await communicator.connect()
            self.assertTrue(connected)
            initial_message = await communicator.receive_json_from(timeout=1)
            self.assertEqual(initial_message["kind"], "backoffice-ready")
            self.assertEqual(initial_message["channel"], "orders")

            def trigger_refresh():
                order.comment = "Уточнить сироп"
                with self.captureOnCommitCallbacks(execute=True):
                    order.save(update_fields=["comment", "updated_at"])

            await sync_to_async(trigger_refresh, thread_sensitive=True)()

            refresh_message = await communicator.receive_json_from(timeout=1)
            self.assertEqual(refresh_message["kind"], "backoffice-refresh")
            self.assertEqual(refresh_message["channel"], "orders")
            await communicator.disconnect()

        async_to_sync(scenario)()

    def test_backoffice_shifts_websocket_receives_refresh_signal(self):
        self.client.force_login(self.manager)
        communicator = WebsocketCommunicator(
            application,
            "/ws/backoffice/shifts/",
            headers=self._backoffice_ws_headers(),
        )

        async def scenario():
            connected, _ = await communicator.connect()
            self.assertTrue(connected)
            initial_message = await communicator.receive_json_from(timeout=1)
            self.assertEqual(initial_message["kind"], "backoffice-ready")
            self.assertEqual(initial_message["channel"], "shifts")

            def trigger_refresh():
                with self.captureOnCommitCallbacks(execute=True):
                    ActionLog.objects.create(
                        action_type=ActionLog.ActionType.SHIFT_OPENED,
                        description="Тестовый live refresh смен",
                    )

            await sync_to_async(trigger_refresh, thread_sensitive=True)()

            refresh_message = await communicator.receive_json_from(timeout=1)
            self.assertEqual(refresh_message["kind"], "backoffice-refresh")
            self.assertEqual(refresh_message["channel"], "shifts")
            await communicator.disconnect()

        async_to_sync(scenario)()

    def test_backoffice_inventory_websocket_receives_refresh_signal(self):
        self.client.force_login(self.manager)
        communicator = WebsocketCommunicator(
            application,
            "/ws/backoffice/inventory/",
            headers=self._backoffice_ws_headers(),
        )

        async def scenario():
            connected, _ = await communicator.connect()
            self.assertTrue(connected)
            initial_message = await communicator.receive_json_from(timeout=1)
            self.assertEqual(initial_message["kind"], "backoffice-ready")
            self.assertEqual(initial_message["channel"], "inventory")

            def trigger_refresh():
                with self.captureOnCommitCallbacks(execute=True):
                    ActionLog.objects.create(
                        action_type=ActionLog.ActionType.STOCK_WRITEOFF,
                        description="Тестовый live refresh склада",
                    )

            await sync_to_async(trigger_refresh, thread_sensitive=True)()

            refresh_message = await communicator.receive_json_from(timeout=1)
            self.assertEqual(refresh_message["kind"], "backoffice-refresh")
            self.assertEqual(refresh_message["channel"], "inventory")
            await communicator.disconnect()

        async_to_sync(scenario)()

    def test_reports_page_shows_analytics_for_period(self):
        create_backoffice_order(
            {
                "customer_name": "Гость 7",
                "phone": "",
                "comment": "",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CARD,
            },
            [(self.item, 2)],
            actor=self.manager,
        )
        create_backoffice_order(
            {
                "customer_name": "Гость наличные",
                "phone": "",
                "comment": "",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CASH,
            },
            [(self.item, 1)],
            actor=self.manager,
        )
        refunded_order = create_backoffice_order(
            {
                "customer_name": "Гость возврат",
                "phone": "",
                "comment": "",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CASH,
            },
            [(self.item, 1)],
            actor=self.manager,
        )
        refunded_order.mark_as_refunded()

        self.client.force_login(self.director)
        response = self.client.get(reverse("backoffice_reports"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Protein Smoothie")
        self.assertContains(response, "Контур оплат по способам")
        self.assertContains(response, "Наличные продажи")
        self.assertContains(response, "Срез по неделям")

        summary = response.context["summary"]
        self.assertEqual(summary["revenue_total"], Decimal("930.00"))
        self.assertEqual(summary["cash_sales_total"], Decimal("310.00"))
        self.assertEqual(summary["cashless_sales_total"], Decimal("620.00"))
        self.assertEqual(summary["refunds_total"], Decimal("310.00"))
        self.assertEqual(summary["cash_refunds_total"], Decimal("310.00"))
        self.assertEqual(summary["net_cash_total"], Decimal("0.00"))
        self.assertEqual(summary["refunded_orders_count"], 1)

        payment_summary = {
            row["payment_method"]: row
            for row in response.context["payment_method_summary"]
        }
        self.assertEqual(payment_summary[CustomerOrder.PaymentMethod.CARD]["paid_total"], "620.00")
        self.assertEqual(payment_summary[CustomerOrder.PaymentMethod.CASH]["net_total"], "0.00")
        self.assertEqual(payment_summary[CustomerOrder.PaymentMethod.CASH]["refunded_total"], "310.00")

        self.assertEqual(len(response.context["revenue_by_day"]), 1)
        self.assertEqual(response.context["revenue_by_day"][0]["net_cash_total"], Decimal("0.00"))
        self.assertEqual(len(response.context["revenue_by_week"]), 1)
        self.assertEqual(response.context["revenue_by_week"][0]["cashless_sales_total"], Decimal("620.00"))

    def test_reports_page_filters_by_source_and_payment_method(self):
        create_backoffice_order(
            {
                "customer_name": "Гость карта",
                "phone": "",
                "comment": "",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CARD,
            },
            [(self.item, 1)],
            actor=self.manager,
        )
        create_backoffice_order(
            {
                "customer_name": "Гость наличные",
                "phone": "",
                "comment": "",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CASH,
            },
            [(self.item, 1)],
            actor=self.manager,
        )
        create_public_order(
            {
                "customer_name": "Гость сайта",
                "phone": "",
                "comment": "",
            },
            [(self.item, 1)],
        )

        self.client.force_login(self.director)
        response = self.client.get(
            reverse("backoffice_reports"),
            {
                "date_from": timezone.localdate().isoformat(),
                "date_to": timezone.localdate().isoformat(),
                "source": CustomerOrder.Source.WEBSITE,
                "payment_method": CustomerOrder.PaymentMethod.ONLINE,
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Источник: Публичная страница")
        self.assertContains(response, "Оплата: Онлайн")

        summary = response.context["summary"]
        self.assertEqual(summary["orders_count"], 1)
        self.assertEqual(summary["paid_orders_count"], 1)
        self.assertEqual(summary["revenue_total"], Decimal("310.00"))
        self.assertEqual(summary["cash_sales_total"], Decimal("0.00"))
        self.assertEqual(summary["cashless_sales_total"], Decimal("310.00"))

        self.assertEqual(len(response.context["source_summary"]), 1)
        self.assertEqual(
            response.context["source_summary"][0]["source"],
            CustomerOrder.Source.WEBSITE,
        )
        self.assertEqual(len(response.context["payment_method_summary"]), 1)
        self.assertEqual(
            response.context["payment_method_summary"][0]["payment_method"],
            CustomerOrder.PaymentMethod.ONLINE,
        )
        self.assertEqual(len(response.context["top_menu_items"]), 1)
        self.assertEqual(response.context["top_menu_items"][0]["orders_count"], 1)

    def test_reports_page_presets_support_refunds_mode(self):
        create_backoffice_order(
            {
                "customer_name": "Гость карта",
                "phone": "",
                "comment": "",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CARD,
            },
            [(self.item, 1)],
            actor=self.manager,
        )
        refunded_order = create_backoffice_order(
            {
                "customer_name": "Гость возврат",
                "phone": "",
                "comment": "",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CASH,
            },
            [(self.item, 2)],
            actor=self.manager,
        )
        refunded_order.mark_as_refunded()

        self.client.force_login(self.director)
        response = self.client.get(
            reverse("backoffice_reports"),
            {
                "date_from": timezone.localdate().isoformat(),
                "date_to": timezone.localdate().isoformat(),
                "payment_scope": "refunded",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Касса backoffice")
        self.assertContains(response, "Онлайн-витрина")
        self.assertContains(response, "Все возвраты")
        self.assertContains(response, "Контур: Только возвраты")

        summary = response.context["summary"]
        self.assertEqual(summary["orders_count"], 1)
        self.assertEqual(summary["paid_orders_count"], 0)
        self.assertEqual(summary["refunded_orders_count"], 1)
        self.assertEqual(summary["revenue_total"], Decimal("0.00"))
        self.assertEqual(summary["refunds_total"], Decimal("620.00"))
        self.assertEqual(summary["cash_refunds_total"], Decimal("620.00"))
        self.assertEqual(summary["net_cash_total"], Decimal("-620.00"))

        active_presets = [preset["key"] for preset in response.context["report_presets"] if preset["is_active"]]
        self.assertEqual(active_presets, ["refunds"])
        self.assertEqual(len(response.context["payment_method_summary"]), 1)
        self.assertEqual(
            response.context["payment_method_summary"][0]["payment_method"],
            CustomerOrder.PaymentMethod.CASH,
        )

    def test_reports_page_exports_csv_with_active_filters(self):
        create_public_order(
            {
                "customer_name": "Гость сайта",
                "phone": "",
                "comment": "",
            },
            [(self.item, 1)],
        )

        self.client.force_login(self.director)
        response = self.client.get(
            reverse("backoffice_reports"),
            {
                "date_from": timezone.localdate().isoformat(),
                "date_to": timezone.localdate().isoformat(),
                "source": CustomerOrder.Source.WEBSITE,
                "payment_method": CustomerOrder.PaymentMethod.ONLINE,
                "export": "csv",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn("freshbalance-report", response["Content-Disposition"])

        decoded = response.content.decode("utf-8-sig")
        rows = list(csv.reader(io.StringIO(decoded)))
        self.assertIn(["Сводка"], rows)
        self.assertIn(["Фильтры", "Источник: Публичная страница, Оплата: Онлайн"], rows)
        self.assertIn(["Способы оплаты"], rows)
        self.assertIn(["Онлайн", "Нет", "1", "310.00", "0", "0.00", "310.00"], rows)

    def test_reports_page_exports_xlsx_for_refunds_preset(self):
        refunded_order = create_backoffice_order(
            {
                "customer_name": "Гость возврат",
                "phone": "",
                "comment": "",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CASH,
            },
            [(self.item, 2)],
            actor=self.manager,
        )
        refunded_order.mark_as_refunded()

        self.client.force_login(self.director)
        response = self.client.get(
            reverse("backoffice_reports"),
            {
                "date_from": timezone.localdate().isoformat(),
                "date_to": timezone.localdate().isoformat(),
                "payment_scope": "refunded",
                "export": "xlsx",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["Content-Type"],
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        workbook = load_workbook(io.BytesIO(response.content))
        self.assertEqual(workbook.sheetnames[0], "Сводка")
        summary_sheet = workbook["Сводка"]
        self.assertEqual(summary_sheet["A1"].value, "Сводка")
        self.assertEqual(summary_sheet["A6"].value, "Заказы")
        self.assertEqual(summary_sheet["B6"].value, 1)
        self.assertEqual(summary_sheet["A9"].value, "Выручка")
        self.assertEqual(summary_sheet["B9"].value, 0)
        payment_sheet = workbook["Способы оплаты"]
        self.assertEqual(payment_sheet["A4"].value, "Наличные")
        self.assertEqual(payment_sheet["G4"].value, -620)

    def test_backoffice_reports_live_endpoint_returns_fragments(self):
        create_backoffice_order(
            {
                "customer_name": "Live отчет карта",
                "phone": "",
                "comment": "",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CARD,
            },
            [(self.item, 1)],
            actor=self.manager,
        )
        refunded_order = create_backoffice_order(
            {
                "customer_name": "Live отчет возврат",
                "phone": "",
                "comment": "",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CASH,
            },
            [(self.item, 1)],
            actor=self.manager,
        )
        refunded_order.mark_as_refunded()

        self.client.force_login(self.director)
        response = self.client.get(
            reverse("backoffice_reports_live"),
            {
                "date_from": timezone.localdate().isoformat(),
                "date_to": timezone.localdate().isoformat(),
            },
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertIn("summary", payload["fragments"])
        self.assertIn("menu_sources", payload["fragments"])
        self.assertIn("payments_writeoffs", payload["fragments"])
        self.assertIn("revenue_trends", payload["fragments"])
        self.assertIn("ingredients_actions", payload["fragments"])
        self.assertIn("Выручка", payload["fragments"]["summary"])
        self.assertIn("Наличные продажи", payload["fragments"]["summary"])
        self.assertIn("Топ позиций меню", payload["fragments"]["menu_sources"])
        self.assertIn("Контур оплат по способам", payload["fragments"]["payments_writeoffs"])
        self.assertIn("Срез по неделям", payload["fragments"]["revenue_trends"])
        self.assertIn("Последние действия", payload["fragments"]["ingredients_actions"])

    def test_backoffice_reports_websocket_receives_refresh_signal(self):
        self.client.force_login(self.director)
        communicator = WebsocketCommunicator(
            application,
            "/ws/backoffice/reports/",
            headers=self._backoffice_ws_headers(),
        )

        async def scenario():
            connected, _ = await communicator.connect()
            self.assertTrue(connected)
            initial_message = await communicator.receive_json_from(timeout=1)
            self.assertEqual(initial_message["kind"], "backoffice-ready")
            self.assertEqual(initial_message["channel"], "reports")

            def trigger_refresh():
                with self.captureOnCommitCallbacks(execute=True):
                    ActionLog.objects.create(
                        action_type=ActionLog.ActionType.ORDER_CREATED,
                        description="Тестовый live refresh отчетов",
                    )

            await sync_to_async(trigger_refresh, thread_sensitive=True)()

            refresh_message = await communicator.receive_json_from(timeout=1)
            self.assertEqual(refresh_message["kind"], "backoffice-refresh")
            self.assertEqual(refresh_message["channel"], "reports")
            await communicator.disconnect()

        async_to_sync(scenario)()

    def test_backoffice_notifications_live_endpoint_returns_fragment(self):
        self.banana.min_stock_level = Decimal("1200.00")
        self.banana.save(update_fields=["min_stock_level"])
        StockBatch.objects.create(
            ingredient=self.banana,
            quantity_received=Decimal("40.00"),
            quantity_remaining=Decimal("40.00"),
            expires_at=timezone.localdate() - timedelta(days=1),
        )
        ShiftClosure.objects.create(
            shift_session=None,
            opened_by=self.manager,
            closed_by=self.director,
            opened_by_name=self.manager.get_username(),
            opened_by_role="Менеджер",
            closed_by_name=self.director.get_username(),
            closed_by_role="Директор",
            started_at=timezone.now() - timedelta(hours=6),
            closed_at=timezone.now() - timedelta(hours=1),
            opening_cash_amount=Decimal("500.00"),
            expected_cash_amount=Decimal("710.00"),
            actual_cash_amount=Decimal("680.00"),
            cash_variance_amount=Decimal("-30.00"),
            orders_count=2,
            paid_orders_count=2,
            revenue_total=Decimal("620.00"),
            average_check=Decimal("310.00"),
            cash_sales_total=Decimal("310.00"),
            cashless_sales_total=Decimal("310.00"),
            cash_refunds_total=Decimal("0.00"),
            cash_operations_total=Decimal("0.00"),
        )

        self.client.force_login(self.manager)
        response = self.client.get(reverse("backoffice_notifications_live"))

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertIn("Системные уведомления", payload["fragment"])
        self.assertIn("Есть просроченные партии", payload["fragment"])
        self.assertIn("Минимальные остатки требуют пополнения", payload["fragment"])
        self.assertIn("Последние закрытия смен требуют проверки", payload["fragment"])

    def test_backoffice_alerts_websocket_receives_refresh_signal(self):
        self.client.force_login(self.manager)
        communicator = WebsocketCommunicator(
            application,
            "/ws/backoffice/alerts/",
            headers=self._backoffice_ws_headers(),
        )

        async def scenario():
            connected, _ = await communicator.connect()
            self.assertTrue(connected)
            initial_message = await communicator.receive_json_from(timeout=1)
            self.assertEqual(initial_message["kind"], "backoffice-ready")
            self.assertEqual(initial_message["channel"], "alerts")

            def trigger_refresh():
                with self.captureOnCommitCallbacks(execute=True):
                    ActionLog.objects.create(
                        action_type=ActionLog.ActionType.STOCK_RECEIPT,
                        description="Тестовый live refresh уведомлений",
                    )

            await sync_to_async(trigger_refresh, thread_sensitive=True)()

            refresh_message = await communicator.receive_json_from(timeout=1)
            self.assertEqual(refresh_message["kind"], "backoffice-refresh")
            self.assertEqual(refresh_message["channel"], "alerts")
            await communicator.disconnect()

        async_to_sync(scenario)()

    def test_backoffice_alert_acknowledgement_hides_alert_only_for_current_user(self):
        banana_batch = self.banana.batches.first()
        banana_batch.quantity_remaining = Decimal("0.00")
        banana_batch.save(update_fields=["quantity_remaining"])

        self.client.force_login(self.manager)
        response = self.client.get(reverse("backoffice_inventory"))
        self.assertContains(response, "Критический остаток ингредиентов")

        ack_response = self.client.post(
            reverse("backoffice_notification_acknowledge"),
            {
                "alert_key": "critical_stock",
                "fingerprint": f"ingredient:{self.banana.pk}",
            },
        )

        self.assertEqual(ack_response.status_code, 200)
        self.assertTrue(ack_response.json()["ok"])
        self.assertNotIn("Критический остаток ингредиентов", ack_response.json()["fragment"])
        self.assertTrue(
            BackofficeAlertAcknowledgement.objects.filter(
                user=self.manager,
                alert_key="critical_stock",
                fingerprint=f"ingredient:{self.banana.pk}",
            ).exists()
        )

        response_after = self.client.get(reverse("backoffice_inventory"))
        self.assertNotContains(response_after, "Критический остаток ингредиентов")

        self.client.force_login(self.director)
        director_response = self.client.get(reverse("backoffice_inventory"))
        self.assertContains(director_response, "Критический остаток ингредиентов")

    def test_backoffice_notifications_center_page_shows_current_hidden_and_history(self):
        banana_batch = self.banana.batches.first()
        banana_batch.quantity_remaining = Decimal("0.00")
        banana_batch.save(update_fields=["quantity_remaining"])
        BackofficeAlertAcknowledgement.objects.create(
            user=self.manager,
            alert_key="critical_stock",
            fingerprint=f"ingredient:{self.banana.pk}",
        )
        BackofficeAlertAcknowledgement.objects.create(
            user=self.manager,
            alert_key="critical_stock",
            fingerprint="ingredient:999",
        )

        self.client.force_login(self.manager)
        response = self.client.get(reverse("backoffice_notifications"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Центр уведомлений")
        self.assertContains(response, "Скрытые до изменения")
        self.assertContains(response, "История квитирования")
        self.assertContains(response, "Критический остаток ингредиентов")
        self.assertContains(response, "Этот тип сигнала возникал 2 раз.")

    def test_backoffice_notifications_center_filters_search_and_severity(self):
        banana_batch = self.banana.batches.first()
        banana_batch.quantity_remaining = Decimal("0.00")
        banana_batch.save(update_fields=["quantity_remaining"])
        yogurt_batch = self.yogurt.batches.first()
        yogurt_batch.expires_at = timezone.localdate() - timedelta(days=1)
        yogurt_batch.save(update_fields=["expires_at"])
        self._create_active_shift(started_at=timezone.now() - timedelta(hours=17))

        self.client.force_login(self.manager)
        search_response = self.client.get(
            reverse("backoffice_notifications"),
            {"query": "просроченные партии"},
        )

        self.assertEqual(search_response.status_code, 200)
        self.assertContains(search_response, "Есть просроченные партии")
        self.assertEqual(
            [alert["key"] for alert in search_response.context["current_alerts"]],
            ["expired_batches"],
        )
        self.assertEqual(search_response.context["notifications_summary"]["current_count"], 1)
        self.assertContains(search_response, 'value="просроченные партии"', html=False)

        severity_response = self.client.get(
            reverse("backoffice_notifications"),
            {"severity": "warning"},
        )

        self.assertEqual(severity_response.status_code, 200)
        self.assertContains(severity_response, "Открытые смены висят слишком долго")
        self.assertEqual(
            [alert["key"] for alert in severity_response.context["current_alerts"]],
            ["stale_shifts"],
        )
        self.assertEqual(severity_response.context["notifications_summary"]["current_count"], 1)

    def test_backoffice_notifications_center_live_endpoint_returns_fragments(self):
        banana_batch = self.banana.batches.first()
        banana_batch.quantity_remaining = Decimal("0.00")
        banana_batch.save(update_fields=["quantity_remaining"])
        BackofficeAlertAcknowledgement.objects.create(
            user=self.manager,
            alert_key="critical_stock",
            fingerprint=f"ingredient:{self.banana.pk}",
        )

        self.client.force_login(self.manager)
        response = self.client.get(reverse("backoffice_notifications_center_live"))

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertIn("summary", payload["fragments"])
        self.assertIn("current", payload["fragments"])
        self.assertIn("history", payload["fragments"])
        self.assertIn("Активные сигналы", payload["fragments"]["summary"])
        self.assertIn("Скрытые до изменения", payload["fragments"]["current"])
        self.assertIn("История квитирования", payload["fragments"]["history"])

    def test_backoffice_notifications_center_live_endpoint_respects_filters(self):
        banana_batch = self.banana.batches.first()
        banana_batch.quantity_remaining = Decimal("0.00")
        banana_batch.save(update_fields=["quantity_remaining"])
        yogurt_batch = self.yogurt.batches.first()
        yogurt_batch.expires_at = timezone.localdate() - timedelta(days=1)
        yogurt_batch.save(update_fields=["expires_at"])

        self.client.force_login(self.manager)
        response = self.client.get(
            reverse("backoffice_notifications_center_live"),
            {"query": "просроченные"},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertIn("Есть просроченные партии", payload["fragments"]["current"])
        self.assertNotIn("Критический остаток ингредиентов", payload["fragments"]["current"])

    def test_backoffice_notifications_center_exports_filtered_csv(self):
        banana_batch = self.banana.batches.first()
        banana_batch.quantity_remaining = Decimal("0.00")
        banana_batch.save(update_fields=["quantity_remaining"])
        BackofficeAlertAcknowledgement.objects.create(
            user=self.manager,
            alert_key="critical_stock",
            fingerprint=f"ingredient:{self.banana.pk}",
        )
        BackofficeAlertAcknowledgement.objects.create(
            user=self.manager,
            alert_key="critical_stock",
            fingerprint="ingredient:999",
        )

        self.client.force_login(self.manager)
        response = self.client.get(
            reverse("backoffice_notifications"),
            {
                "query": "критический",
                "history_state": "active",
                "export": "csv",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        content = response.content.decode("utf-8-sig")
        self.assertIn("Фильтры", content)
        self.assertIn("Критический остаток ингредиентов", content)
        self.assertIn(f"ingredient:{self.banana.pk}", content)
        self.assertNotIn("ingredient:999", content)
        self.assertIn("Сигнал еще активен", content)

    def test_backoffice_notifications_center_saves_and_renders_filter_preset(self):
        self.client.force_login(self.manager)

        response = self.client.post(
            reverse("backoffice_notification_preset_save"),
            {
                "name": "Просрочка",
                "query": "просроченные",
                "severity": "urgent",
                "history_state": "",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, f"{reverse('backoffice_notifications')}?query=%D0%BF%D1%80%D0%BE%D1%81%D1%80%D0%BE%D1%87%D0%B5%D0%BD%D0%BD%D1%8B%D0%B5&severity=urgent")
        preset = BackofficeNotificationPreset.objects.get(user=self.manager, name="Просрочка")
        self.assertEqual(preset.query, "просроченные")
        self.assertEqual(preset.severity, "urgent")

        page_response = self.client.get(reverse("backoffice_notifications"), {"query": "просроченные", "severity": "urgent"})

        self.assertEqual(page_response.status_code, 200)
        self.assertContains(page_response, "Просрочка")
        self.assertTrue(page_response.context["notification_presets"][0]["is_active"])

    def test_backoffice_notification_preset_delete_removes_only_current_users_preset(self):
        preset = BackofficeNotificationPreset.objects.create(
            user=self.manager,
            name="Управляющий",
            query="критический",
            severity="urgent",
        )
        BackofficeNotificationPreset.objects.create(
            user=self.director,
            name="Директор",
            query="смена",
            severity="warning",
        )

        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("backoffice_notification_preset_delete", args=[preset.pk]),
            {
                "query": "критический",
                "severity": "urgent",
                "history_state": "",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            BackofficeNotificationPreset.objects.filter(user=self.manager, name="Управляющий").exists()
        )
        self.assertTrue(
            BackofficeNotificationPreset.objects.filter(user=self.director, name="Директор").exists()
        )

    def test_backoffice_notifications_acknowledge_filtered_hides_only_matching_alerts(self):
        banana_batch = self.banana.batches.first()
        banana_batch.quantity_remaining = Decimal("0.00")
        banana_batch.save(update_fields=["quantity_remaining"])
        yogurt_batch = self.yogurt.batches.first()
        yogurt_batch.expires_at = timezone.localdate() - timedelta(days=1)
        yogurt_batch.save(update_fields=["expires_at"])

        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("backoffice_notifications_acknowledge_filtered"),
            {
                "query": "просроченные",
                "severity": "urgent",
                "history_state": "",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            BackofficeAlertAcknowledgement.objects.filter(
                user=self.manager,
                alert_key="expired_batches",
                fingerprint=f"batch:{yogurt_batch.pk}",
            ).exists()
        )
        self.assertFalse(
            BackofficeAlertAcknowledgement.objects.filter(
                user=self.manager,
                alert_key="critical_stock",
            ).exists()
        )

    def test_procurement_page_creates_supplier_and_purchase_order(self):
        self.client.force_login(self.manager)

        supplier_response = self.client.post(
            reverse("backoffice_procurement"),
            {
                "procurement_action": "create_supplier",
                "supplier-name": "Fresh Vendor",
                "supplier-contact_name": "Ирина",
                "supplier-phone": "+7 999 100-20-30",
                "supplier-email": "fresh@example.com",
                "supplier-lead_time_days": "2",
                "supplier-notes": "Пробная поставка",
            },
        )

        self.assertEqual(supplier_response.status_code, 302)
        supplier = Supplier.objects.get(name="Fresh Vendor")

        order_response = self.client.post(
            reverse("backoffice_procurement"),
            {
                "procurement_action": "create_order",
                "purchase-supplier": supplier.pk,
                "purchase-expected_for": (timezone.localdate() + timedelta(days=2)).isoformat(),
                "purchase-comment": "Пополнить бананы и йогурт",
                f"purchase-ingredient_{self.banana.pk}": "300.00",
                f"purchase-ingredient_{self.yogurt.pk}": "400.00",
            },
        )

        self.assertEqual(order_response.status_code, 302)
        purchase_order = PurchaseOrder.objects.get(supplier=supplier)
        self.assertEqual(purchase_order.status, PurchaseOrder.Status.PENDING)
        self.assertEqual(purchase_order.positions_count, 2)
        self.assertTrue(
            ActionLog.objects.filter(
                action_type=ActionLog.ActionType.PURCHASE_ORDER_CREATED,
                target_id=purchase_order.pk,
            ).exists()
        )

    def test_procurement_page_filters_ingredients_by_selected_supplier(self):
        fruit_supplier = Supplier.objects.create(name="Fruit Vendor", lead_time_days=1)
        dairy_supplier = Supplier.objects.create(name="Dairy Vendor", lead_time_days=2)
        self.banana.preferred_supplier = fruit_supplier
        self.banana.save(update_fields=["preferred_supplier"])
        self.yogurt.preferred_supplier = dairy_supplier
        self.yogurt.save(update_fields=["preferred_supplier"])

        self.client.force_login(self.manager)
        response = self.client.get(
            reverse("backoffice_procurement"),
            {"supplier": fruit_supplier.pk},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Форма отфильтрована по поставщику")
        self.assertContains(response, "Банан")
        self.assertNotContains(response, "Йогурт")

    def test_procurement_page_exports_csv_with_supplier_filter(self):
        fruit_supplier = Supplier.objects.create(name="Fruit Vendor", lead_time_days=1)
        dairy_supplier = Supplier.objects.create(name="Dairy Vendor", lead_time_days=2)
        self.banana.preferred_supplier = fruit_supplier
        self.banana.save(update_fields=["preferred_supplier"])
        self.yogurt.preferred_supplier = dairy_supplier
        self.yogurt.save(update_fields=["preferred_supplier"])
        purchase_order = PurchaseOrder.objects.create(
            supplier=fruit_supplier,
            created_by=self.manager,
        )
        purchase_order.items.create(ingredient=self.banana, quantity=Decimal("220.00"))

        self.client.force_login(self.manager)
        response = self.client.get(
            reverse("backoffice_procurement"),
            {
                "supplier": fruit_supplier.pk,
                "export": "csv",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        content = response.content.decode("utf-8-sig")
        self.assertIn("Сводка", content)
        self.assertIn("Fruit Vendor", content)
        self.assertIn(purchase_order.number, content)
        self.assertNotIn("Dairy Vendor", content)

    def test_backoffice_procurement_live_endpoint_returns_fragments(self):
        supplier = Supplier.objects.create(name="Fresh Vendor", lead_time_days=2)
        self.banana.preferred_supplier = supplier
        self.banana.min_stock_level = Decimal("1200.00")
        self.banana.save(update_fields=["preferred_supplier", "min_stock_level"])
        purchase_order = PurchaseOrder.objects.create(
            supplier=supplier,
            created_by=self.manager,
            expected_for=timezone.localdate() + timedelta(days=2),
        )
        PurchaseOrderItem.objects.create(
            purchase_order=purchase_order,
            ingredient=self.banana,
            quantity=Decimal("250.00"),
        )

        self.client.force_login(self.manager)
        response = self.client.get(
            reverse("backoffice_procurement_live"),
            {
                "supplier": supplier.pk,
                "po": purchase_order.number,
            },
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertIn("metrics", payload["fragments"])
        self.assertIn("success_purchase_order", payload["fragments"])
        self.assertIn("planning", payload["fragments"])
        self.assertIn("recent_purchase_orders", payload["fragments"])
        self.assertIn("side_panels", payload["fragments"])
        self.assertIn("Поставщики", payload["fragments"]["metrics"])
        self.assertIn(purchase_order.number, payload["fragments"]["success_purchase_order"])
        self.assertIn(supplier.name, payload["fragments"]["success_purchase_order"])
        self.assertIn("План пополнения по поставщикам", payload["fragments"]["planning"])
        self.assertIn("Последние заказы поставщикам", payload["fragments"]["recent_purchase_orders"])
        self.assertIn("Что нужно пополнить", payload["fragments"]["side_panels"])

    def test_receiving_purchase_order_creates_stock_batches(self):
        supplier = Supplier.objects.create(name="Morning Supply", lead_time_days=1)
        purchase_order = PurchaseOrder.objects.create(
            supplier=supplier,
            created_by=self.manager,
        )
        purchase_order.items.create(ingredient=self.banana, quantity=Decimal("250.00"))

        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("backoffice_procurement"),
            {
                "procurement_action": "receive_order",
                "purchase_order_id": purchase_order.pk,
            },
        )

        self.assertEqual(response.status_code, 302)
        purchase_order.refresh_from_db()
        self.assertEqual(purchase_order.status, PurchaseOrder.Status.RECEIVED)
        self.assertTrue(
            StockBatch.objects.filter(
                ingredient=self.banana,
                supplier="Morning Supply",
                batch_code__startswith=purchase_order.number,
            ).exists()
        )
        self.assertTrue(
            ActionLog.objects.filter(
                action_type=ActionLog.ActionType.PURCHASE_ORDER_RECEIVED,
                target_id=purchase_order.pk,
            ).exists()
        )

    def test_stocktake_reconciles_shortage_and_surplus(self):
        self.client.force_login(self.manager)

        response = self.client.post(
            reverse("backoffice_stocktake"),
            {
                "is_shift_close": "on",
                "comment": "Вечерний пересчет",
                f"actual_{self.banana.pk}": "880.00",
                f"reason_{self.banana.pk}": "production_gap",
                f"note_{self.banana.pk}": "Часть расхода не была проведена в смене",
                f"actual_{self.yogurt.pk}": "1050.00",
                f"reason_{self.yogurt.pk}": "unrecorded_receipt",
                f"note_{self.yogurt.pk}": "Партия пришла до фиксации в системе",
            },
        )

        self.assertEqual(response.status_code, 302)
        session = StocktakeSession.objects.get()
        self.assertTrue(session.is_shift_close)
        self.assertEqual(session.lines.count(), 2)
        self.assertEqual(Ingredient.objects.get(pk=self.banana.pk).available_quantity, Decimal("880.00"))
        self.assertEqual(Ingredient.objects.get(pk=self.yogurt.pk).available_quantity, Decimal("1050.00"))
        banana_line = session.lines.get(ingredient=self.banana)
        yogurt_line = session.lines.get(ingredient=self.yogurt)
        self.assertEqual(banana_line.discrepancy_reason, "production_gap")
        self.assertEqual(yogurt_line.discrepancy_reason, "unrecorded_receipt")
        self.assertTrue(
            StockMovement.objects.filter(
                ingredient=self.banana,
                movement_type=StockMovement.MovementType.STOCKTAKE_SHORTAGE,
            ).exists()
        )
        self.assertTrue(
            StockMovement.objects.filter(
                ingredient=self.yogurt,
                movement_type=StockMovement.MovementType.STOCKTAKE_SURPLUS,
            ).exists()
        )
        self.assertTrue(
            ActionLog.objects.filter(
                action_type=ActionLog.ActionType.STOCKTAKE_COMPLETED,
                target_id=session.pk,
            ).exists()
        )

    def test_stocktake_requires_reason_for_discrepancy(self):
        self.client.force_login(self.manager)

        response = self.client.post(
            reverse("backoffice_stocktake"),
            {
                "comment": "Пересчет без причины",
                f"actual_{self.banana.pk}": "900.00",
                f"actual_{self.yogurt.pk}": "1000.00",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Укажите причину расхождения.")
        self.assertFalse(StocktakeSession.objects.exists())

    def test_stocktake_report_shows_reason_summary(self):
        self.client.force_login(self.manager)
        self.client.post(
            reverse("backoffice_stocktake"),
            {
                "comment": "Сводка по причинам",
                f"actual_{self.banana.pk}": "950.00",
                f"reason_{self.banana.pk}": "count_error",
                f"note_{self.banana.pk}": "Повторный пересчет выявил ошибку",
                f"actual_{self.yogurt.pk}": "1000.00",
            },
        )

        response = self.client.get(reverse("backoffice_stocktake"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Причины расхождений")
        self.assertContains(response, "Ошибка пересчета")
        self.assertContains(response, "Проблемные ингредиенты")

    def test_stocktake_page_exports_csv_for_selected_period(self):
        self.client.force_login(self.manager)
        self.client.post(
            reverse("backoffice_stocktake"),
            {
                "comment": "Экспорт расхождений",
                f"actual_{self.banana.pk}": "940.00",
                f"reason_{self.banana.pk}": "count_error",
                f"note_{self.banana.pk}": "Ошиблись в ручном пересчете",
                f"actual_{self.yogurt.pk}": "1000.00",
            },
        )
        session = StocktakeSession.objects.get()

        response = self.client.get(
            reverse("backoffice_stocktake"),
            {
                "date_from": timezone.localdate().isoformat(),
                "date_to": timezone.localdate().isoformat(),
                "export": "csv",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        content = response.content.decode("utf-8-sig")
        self.assertIn("Сводка", content)
        self.assertIn("Причины", content)
        self.assertIn("Ошибка пересчета", content)
        self.assertIn(session.number, content)

    def test_backoffice_stocktake_live_endpoint_returns_fragments(self):
        session = StocktakeSession.objects.create(
            created_by=self.manager,
            is_shift_close=True,
            comment="Live пересчет",
        )
        StocktakeLine.objects.create(
            session=session,
            ingredient=self.banana,
            expected_quantity=Decimal("1000.00"),
            actual_quantity=Decimal("920.00"),
            discrepancy_reason=StocktakeLine.DiscrepancyReason.COUNT_ERROR,
            note="Ошиблись при ручном пересчете",
        )

        self.client.force_login(self.manager)
        response = self.client.get(
            reverse("backoffice_stocktake_live"),
            {
                "session": session.number,
                "date_from": timezone.localdate().isoformat(),
                "date_to": timezone.localdate().isoformat(),
            },
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertIn("metrics", payload["fragments"])
        self.assertIn("success_session", payload["fragments"])
        self.assertIn("side_panels", payload["fragments"])
        self.assertIn("report_body", payload["fragments"])
        self.assertIn("Инвентаризации", payload["fragments"]["metrics"])
        self.assertIn(session.number, payload["fragments"]["success_session"])
        self.assertIn("Последние пересчеты", payload["fragments"]["side_panels"])
        self.assertIn("Причины расхождений", payload["fragments"]["report_body"])
        self.assertIn("Ошибка пересчета", payload["fragments"]["report_body"])

    def test_shift_open_creates_active_session(self):
        self.client.force_login(self.manager)

        response = self.client.post(
            reverse("backoffice_shift_open"),
            {
                "shift_action": "open_shift",
                "started_at": (timezone.localtime() - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M"),
                "opening_cash_amount": "1500.00",
                "assigned_staff": [self.barista.pk],
                "comment": "Утренняя смена",
            },
        )

        self.assertEqual(response.status_code, 302)
        shift_session = ShiftSession.objects.get()
        self.assertEqual(shift_session.status, ShiftSession.Status.OPEN)
        self.assertEqual(shift_session.opened_by, self.manager)
        self.assertEqual(shift_session.opening_cash_amount, Decimal("1500.00"))
        self.assertTrue(shift_session.assigned_staff.filter(pk=self.manager.pk).exists())
        self.assertTrue(shift_session.assigned_staff.filter(pk=self.barista.pk).exists())
        self.assertTrue(
            ActionLog.objects.filter(
                action_type=ActionLog.ActionType.SHIFT_OPENED,
                target_id=shift_session.pk,
            ).exists()
        )

    def test_shift_open_page_exports_xlsx_snapshot(self):
        shift_session = ShiftSession.objects.create(
            opened_by=self.manager,
            opened_by_name=self.manager.username,
            opened_by_role="Менеджер",
            started_at=timezone.now() - timedelta(hours=2),
            opening_cash_amount=Decimal("1500.00"),
            assigned_staff_summary=[],
        )
        shift_session.assigned_staff.set([self.manager, self.barista])
        ShiftCashOperation.objects.create(
            shift_session=shift_session,
            operation_type=ShiftCashOperation.OperationType.CASH_IN,
            amount=Decimal("200.00"),
            note="Размен",
            created_by=self.manager,
        )

        self.client.force_login(self.manager)
        response = self.client.get(
            reverse("backoffice_shift_open"),
            {"export": "xlsx"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["Content-Type"],
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        workbook = load_workbook(io.BytesIO(response.content))
        self.assertEqual(workbook.sheetnames[0], "Сводка")
        summary_sheet = workbook["Сводка"]
        self.assertEqual(summary_sheet["A4"].value, "Активных смен")
        self.assertEqual(summary_sheet["B4"].value, 1)
        active_sheet = workbook["Активные смены"]
        self.assertEqual(active_sheet["A4"].value, shift_session.number)

    def test_shift_cash_operation_updates_shift_cash_flow(self):
        shift_session = ShiftSession.objects.create(
            opened_by=self.manager,
            opened_by_name=self.manager.username,
            opened_by_role="Менеджер",
            started_at=timezone.now() - timedelta(hours=2),
            opening_cash_amount=Decimal("1000.00"),
            assigned_staff_summary=[],
        )
        shift_session.assigned_staff.set([self.manager])

        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("backoffice_shift_open"),
            {
                "shift_action": "cash_operation",
                "shift_session": shift_session.pk,
                "operation_type": ShiftCashOperation.OperationType.CASH_OUT,
                "amount": "150.00",
                "note": "Инкассация",
            },
        )

        self.assertEqual(response.status_code, 302)
        operation = ShiftCashOperation.objects.get()
        self.assertEqual(operation.shift_session, shift_session)
        self.assertEqual(operation.operation_type, ShiftCashOperation.OperationType.CASH_OUT)
        self.assertTrue(
            ActionLog.objects.filter(
                action_type=ActionLog.ActionType.CASH_OPERATION_CREATED,
                target_id=operation.pk,
            ).exists()
        )

    def test_shift_close_creates_snapshot_from_orders_and_stocktake(self):
        shift_session = ShiftSession.objects.create(
            opened_by=self.director,
            opened_by_name=self.director.username,
            opened_by_role="Директор",
            started_at=timezone.now() - timedelta(hours=4),
            opening_cash_amount=Decimal("1200.00"),
            assigned_staff_summary=[],
        )
        shift_session.assigned_staff.set([self.manager, self.barista])
        shift_session.assigned_staff_summary = [
            {
                "user_id": self.manager.pk,
                "username": self.manager.username,
                "name": self.manager.username,
                "role_label": "Менеджер",
            },
            {
                "user_id": self.barista.pk,
                "username": self.barista.username,
                "name": self.barista.username,
                "role_label": "Бариста",
            },
        ]
        shift_session.save(update_fields=["assigned_staff_summary"])

        order = create_backoffice_order(
            {
                "customer_name": "Гость смены",
                "phone": "",
                "comment": "",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CARD,
            },
            [(self.item, 1)],
            actor=self.manager,
        )
        create_backoffice_order(
            {
                "customer_name": "Гость наличные",
                "phone": "",
                "comment": "",
                "mark_as_paid": True,
                "payment_method": CustomerOrder.PaymentMethod.CASH,
            },
            [(self.item, 1)],
            actor=self.manager,
        )
        ShiftCashOperation.objects.create(
            shift_session=shift_session,
            operation_type=ShiftCashOperation.OperationType.CASH_OUT,
            amount=Decimal("50.00"),
            note="Инкассация",
            created_by=self.manager,
        )
        self.client.force_login(self.barista)
        self.client.post(
            reverse("backoffice_order_status", args=[order.pk]),
            {"status": CustomerOrder.Status.PREPARING},
        )

        self.client.force_login(self.manager)
        self.client.post(
            reverse("backoffice_stocktake"),
            {
                "is_shift_close": "on",
                "comment": "Финальный пересчет смены",
                f"actual_{self.banana.pk}": "880.00",
                f"reason_{self.banana.pk}": "production_gap",
                f"note_{self.banana.pk}": "Расход кухни не был отражен",
                f"actual_{self.yogurt.pk}": "850.00",
                f"reason_{self.yogurt.pk}": "production_gap",
                f"note_{self.yogurt.pk}": "Расход кухни не был отражен",
            },
        )
        stocktake = StocktakeSession.objects.get()
        started_at = (timezone.localtime() - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
        closed_at = (timezone.localtime() + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M")

        response = self.client.post(
            reverse("backoffice_shift_close"),
            {
                "shift_session": shift_session.pk,
                "started_at": started_at,
                "closed_at": closed_at,
                "actual_cash_amount": "1460.00",
                "stocktake_session": stocktake.pk,
                "comment": "Смена закрыта после инвентаризации",
            },
        )

        self.assertEqual(response.status_code, 302)
        closure = ShiftClosure.objects.get()
        shift_session.refresh_from_db()
        self.assertEqual(closure.shift_session, shift_session)
        self.assertEqual(closure.opened_by, self.director)
        self.assertEqual(closure.stocktake_session, stocktake)
        self.assertEqual(shift_session.status, ShiftSession.Status.CLOSED)
        self.assertEqual(closure.orders_count, 2)
        self.assertEqual(closure.paid_orders_count, 2)
        self.assertEqual(closure.pending_payment_orders_count, 0)
        self.assertEqual(closure.revenue_total, Decimal("620.00"))
        self.assertEqual(closure.opening_cash_amount, Decimal("1200.00"))
        self.assertEqual(closure.cash_sales_total, Decimal("310.00"))
        self.assertEqual(closure.cashless_sales_total, Decimal("310.00"))
        self.assertEqual(closure.cash_operations_total, Decimal("-50.00"))
        self.assertEqual(closure.expected_cash_amount, Decimal("1460.00"))
        self.assertEqual(closure.actual_cash_amount, Decimal("1460.00"))
        self.assertEqual(closure.cash_variance_amount, Decimal("0.00"))
        self.assertEqual(closure.top_menu_item_name, "Protein Smoothie")
        self.assertEqual(closure.assigned_staff_summary[0]["role_label"], "Бариста")
        self.assertEqual(closure.desk_staff_summary[0]["username"], self.manager.username)
        self.assertEqual(closure.kitchen_staff_summary[0]["username"], self.barista.username)
        self.assertEqual(closure.payment_method_summary[0]["label"], CustomerOrder.PaymentMethod.CASH.label)
        self.assertEqual(closure.cash_operation_summary[0]["label"], ShiftCashOperation.OperationType.CASH_OUT.label)
        self.assertTrue(
            ActionLog.objects.filter(
                action_type=ActionLog.ActionType.SHIFT_CLOSED,
                target_id=closure.pk,
            ).exists()
        )

        print_response = self.client.get(reverse("backoffice_shift_close_print", args=[closure.pk]))
        self.assertEqual(print_response.status_code, 200)
        self.assertContains(print_response, closure.number)
        self.assertContains(print_response, self.barista.username)

    def test_shift_close_page_exports_xlsx_with_preview(self):
        shift_session = ShiftSession.objects.create(
            opened_by=self.manager,
            opened_by_name=self.manager.username,
            opened_by_role="Менеджер",
            started_at=timezone.now() - timedelta(hours=3),
            opening_cash_amount=Decimal("1100.00"),
            assigned_staff_summary=[],
        )
        shift_session.assigned_staff.set([self.manager, self.barista])
        ShiftCashOperation.objects.create(
            shift_session=shift_session,
            operation_type=ShiftCashOperation.OperationType.CASH_OUT,
            amount=Decimal("50.00"),
            note="Инкассация",
            created_by=self.manager,
        )

        self.client.force_login(self.manager)
        response = self.client.get(
            reverse("backoffice_shift_close"),
            {
                "shift_session": shift_session.pk,
                "closed_at": (timezone.localtime() + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M"),
                "actual_cash_amount": "1050.00",
                "export": "xlsx",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["Content-Type"],
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        workbook = load_workbook(io.BytesIO(response.content))
        self.assertIn("Preview", workbook.sheetnames)
        self.assertIn("Закрытия", workbook.sheetnames)
        preview_sheet = workbook["Preview"]
        self.assertEqual(preview_sheet["A4"].value, "Смена")
        self.assertEqual(preview_sheet["B4"].value, shift_session.number)
