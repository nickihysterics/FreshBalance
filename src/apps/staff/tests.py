from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.core.models import ShiftClosure, ShiftSession
from apps.staff.models import EmployeeProfile


class StaffAccessTests(TestCase):
    password = "testpass123"

    def setUp(self):
        user_model = get_user_model()

        self.manager = user_model.objects.create_user(
            username="manager_user",
            password=self.password,
            is_staff=True,
        )
        EmployeeProfile.objects.create(user=self.manager, role=EmployeeProfile.Role.MANAGER)

        self.director = user_model.objects.create_user(
            username="director_user",
            password=self.password,
            is_staff=True,
        )
        EmployeeProfile.objects.create(user=self.director, role=EmployeeProfile.Role.DIRECTOR)

        self.operations = user_model.objects.create_user(
            username="operations_user",
            password=self.password,
            is_staff=True,
        )
        EmployeeProfile.objects.create(
            user=self.operations,
            role=EmployeeProfile.Role.OPERATIONS_MANAGER,
        )

        self.waiter = user_model.objects.create_user(
            username="waiter_user",
            password=self.password,
            is_staff=True,
        )
        EmployeeProfile.objects.create(user=self.waiter, role=EmployeeProfile.Role.WAITER)

        self.barista = user_model.objects.create_user(
            username="barista_user",
            password=self.password,
            is_staff=True,
        )
        EmployeeProfile.objects.create(user=self.barista, role=EmployeeProfile.Role.BARISTA)

    def test_login_page_is_available(self):
        response = self.client.get(reverse("staff_login"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Вход в рабочие зоны FreshBalance")

    def test_anonymous_user_is_redirected_to_login(self):
        response = self.client.get(reverse("backoffice_inventory"))

        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("staff_login"), response.url)

    def test_waiter_login_redirects_to_order_desk(self):
        response = self.client.post(
            reverse("staff_login"),
            {"username": self.waiter.username, "password": self.password},
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("backoffice_order_create"))

    def test_waiter_cannot_access_inventory(self):
        self.client.force_login(self.waiter)

        response = self.client.get(reverse("backoffice_inventory"))

        self.assertEqual(response.status_code, 403)

    def test_barista_cannot_access_order_desk(self):
        self.client.force_login(self.barista)

        response = self.client.get(reverse("backoffice_order_create"))

        self.assertEqual(response.status_code, 403)

    def test_manager_can_access_management_overview(self):
        self.client.force_login(self.manager)

        response = self.client.get(reverse("backoffice"))

        self.assertEqual(response.status_code, 200)

    def test_manager_can_access_procurement(self):
        self.client.force_login(self.manager)

        response = self.client.get(reverse("backoffice_procurement"))

        self.assertEqual(response.status_code, 200)

    def test_manager_can_access_stocktake(self):
        self.client.force_login(self.manager)

        response = self.client.get(reverse("backoffice_stocktake"))

        self.assertEqual(response.status_code, 200)

    def test_manager_can_access_shift_close(self):
        self.client.force_login(self.manager)

        response = self.client.get(reverse("backoffice_shift_close"))

        self.assertEqual(response.status_code, 200)

    def test_manager_can_access_shift_open(self):
        self.client.force_login(self.manager)

        response = self.client.get(reverse("backoffice_shift_open"))

        self.assertEqual(response.status_code, 200)

    def test_manager_can_access_shift_close_print(self):
        shift_session = ShiftSession.objects.create(
            opened_by=self.manager,
            opened_by_name=self.manager.username,
            opened_by_role="Менеджер",
            started_at=timezone.now() - timedelta(hours=8),
            opening_cash_amount="1000.00",
        )
        closure = ShiftClosure.objects.create(
            shift_session=shift_session,
            opened_by=self.manager,
            closed_by=self.manager,
            opened_by_name=self.manager.username,
            opened_by_role="Менеджер",
            closed_by_name=self.manager.username,
            closed_by_role="Менеджер",
            started_at=timezone.now() - timedelta(hours=8),
            closed_at=timezone.now(),
        )
        self.client.force_login(self.manager)

        response = self.client.get(reverse("backoffice_shift_close_print", args=[closure.pk]))

        self.assertEqual(response.status_code, 200)

    def test_director_can_access_reports(self):
        self.client.force_login(self.director)

        response = self.client.get(reverse("backoffice_reports"))

        self.assertEqual(response.status_code, 200)

    def test_operations_manager_can_access_reports(self):
        self.client.force_login(self.operations)

        response = self.client.get(reverse("backoffice_reports"))

        self.assertEqual(response.status_code, 200)

    def test_manager_cannot_access_reports(self):
        self.client.force_login(self.manager)

        response = self.client.get(reverse("backoffice_reports"))

        self.assertEqual(response.status_code, 403)

    def test_waiter_cannot_access_procurement(self):
        self.client.force_login(self.waiter)

        response = self.client.get(reverse("backoffice_procurement"))

        self.assertEqual(response.status_code, 403)

    def test_waiter_cannot_access_stocktake(self):
        self.client.force_login(self.waiter)

        response = self.client.get(reverse("backoffice_stocktake"))

        self.assertEqual(response.status_code, 403)

    def test_waiter_cannot_access_shift_close(self):
        self.client.force_login(self.waiter)

        response = self.client.get(reverse("backoffice_shift_close"))

        self.assertEqual(response.status_code, 403)

    def test_waiter_cannot_access_shift_open(self):
        self.client.force_login(self.waiter)

        response = self.client.get(reverse("backoffice_shift_open"))

        self.assertEqual(response.status_code, 403)

    def test_waiter_cannot_access_shift_close_print(self):
        shift_session = ShiftSession.objects.create(
            opened_by=self.manager,
            opened_by_name=self.manager.username,
            opened_by_role="Менеджер",
            started_at=timezone.now() - timedelta(hours=8),
            opening_cash_amount="1000.00",
        )
        closure = ShiftClosure.objects.create(
            shift_session=shift_session,
            opened_by=self.manager,
            closed_by=self.manager,
            opened_by_name=self.manager.username,
            opened_by_role="Менеджер",
            closed_by_name=self.manager.username,
            closed_by_role="Менеджер",
            started_at=timezone.now() - timedelta(hours=8),
            closed_at=timezone.now(),
        )
        self.client.force_login(self.waiter)

        response = self.client.get(reverse("backoffice_shift_close_print", args=[closure.pk]))

        self.assertEqual(response.status_code, 403)

    def test_manager_can_open_inventory_admin(self):
        self.client.force_login(self.manager)

        response = self.client.get("/admin/inventory/ingredient/")

        self.assertEqual(response.status_code, 200)

    def test_waiter_cannot_open_inventory_admin(self):
        self.client.force_login(self.waiter)

        response = self.client.get("/admin/inventory/ingredient/")

        self.assertEqual(response.status_code, 403)

    def test_waiter_can_view_orders_admin_but_not_edit_inventory(self):
        self.client.force_login(self.waiter)

        response = self.client.get("/admin/orders/customerorder/")

        self.assertEqual(response.status_code, 200)
