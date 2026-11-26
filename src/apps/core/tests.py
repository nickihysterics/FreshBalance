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
