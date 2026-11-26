from datetime import timedelta
from decimal import Decimal

from asgiref.sync import async_to_sync, sync_to_async
from channels.testing import WebsocketCommunicator
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.inventory.models import Ingredient, StockBatch
from apps.menu.models import MenuCategory, MenuItem, RecipeItem
from apps.orders.models import CustomerOrder, OrderPayment
from apps.orders.services import process_order_refund, transition_order_status
from workspace.asgi import application


class PublicOrderFlowTests(TestCase):
    def setUp(self):
        category = MenuCategory.objects.create(name="Боулы")
        oats = Ingredient.objects.create(
            name="Овсянка",
            unit=Ingredient.Unit.GRAM,
            calories_per_100_units=Decimal("366.00"),
        )
        milk = Ingredient.objects.create(
            name="Миндальное молоко",
            unit=Ingredient.Unit.MILLILITER,
            calories_per_100_units=Decimal("24.00"),
        )
        StockBatch.objects.create(
            ingredient=oats,
            quantity_received=Decimal("1000.00"),
            quantity_remaining=Decimal("1000.00"),
            expires_at=timezone.localdate() + timedelta(days=3),
        )
        StockBatch.objects.create(
            ingredient=milk,
            quantity_received=Decimal("1000.00"),
            quantity_remaining=Decimal("1000.00"),
            expires_at=timezone.localdate() + timedelta(days=3),
        )

        self.item = MenuItem.objects.create(
            category=category,
            name="Овсяный боул",
            price=Decimal("290.00"),
            output_weight=Decimal("320.00"),
        )
        RecipeItem.objects.create(menu_item=self.item, ingredient=oats, quantity=Decimal("80.00"))
        RecipeItem.objects.create(menu_item=self.item, ingredient=milk, quantity=Decimal("220.00"))

    def test_public_order_creates_paid_order_and_decrements_stock(self):
        response = self.client.post(
            reverse("home"),
            {
                "customer_name": "Ирина",
                "phone": "+79991234567",
                "comment": "",
                f"item_{self.item.pk}": "2",
            },
        )

        self.assertEqual(response.status_code, 302)
        order = CustomerOrder.objects.get()
        self.assertEqual(order.status, CustomerOrder.Status.PAID)
        self.assertEqual(order.payment_status, CustomerOrder.PaymentStatus.PAID)
        self.assertEqual(order.payment_method, CustomerOrder.PaymentMethod.ONLINE)
        self.assertEqual(order.total_amount, Decimal("580.00"))
        self.assertTrue(order.order_number.startswith("FB-"))
        self.assertTrue(
            OrderPayment.objects.filter(
                order=order,
                operation_type=OrderPayment.OperationType.CHARGE,
                payment_method=CustomerOrder.PaymentMethod.ONLINE,
                status=OrderPayment.Status.CAPTURED,
            ).exists()
        )

        oats = Ingredient.objects.get(name="Овсянка")
        milk = Ingredient.objects.get(name="Миндальное молоко")
        self.assertEqual(oats.available_quantity, Decimal("840.00"))
        self.assertEqual(milk.available_quantity, Decimal("560.00"))

    def test_public_order_redirects_to_status_page(self):
        response = self.client.post(
            reverse("home"),
            {
                "customer_name": "Алина",
                "phone": "+79990000001",
                "comment": "Без орехов",
                f"item_{self.item.pk}": "1",
            },
        )

        self.assertEqual(response.status_code, 302)
        order = CustomerOrder.objects.get(customer_name="Алина")
        self.assertEqual(
            response.url,
            reverse("public_order_status_short", args=[order.order_number]),
        )

    def test_public_order_status_and_receipt_pages_render(self):
        self.client.post(
            reverse("home"),
            {
                "customer_name": "Марина",
                "phone": "+79990000002",
                "comment": "Добавить ложку",
                f"item_{self.item.pk}": "1",
            },
        )
        order = CustomerOrder.objects.get(customer_name="Марина")
        payment = OrderPayment.objects.get(
            order=order,
            operation_type=OrderPayment.OperationType.CHARGE,
        )

        status_response = self.client.get(reverse("public_order_status_short", args=[order.order_number]))
        receipt_response = self.client.get(reverse("public_order_receipt_short", args=[order.order_number]))

        self.assertEqual(status_response.status_code, 200)
        self.assertContains(status_response, "Статус заказа")
        self.assertContains(status_response, order.order_number)
        self.assertContains(status_response, "Открыть чек оплаты")
        self.assertContains(status_response, "Овсяный боул")
        self.assertContains(status_response, "Что делать сейчас")
        self.assertContains(status_response, "Заказ в очереди")
        self.assertContains(status_response, "Короткая ссылка на статус")
        self.assertContains(status_response, "data-toast-region", html=False)
        self.assertContains(status_response, "data-sse-url", html=False)
        self.assertContains(status_response, "data-ws-path", html=False)
        self.assertContains(status_response, "Уведомления браузера")
        self.assertContains(status_response, "data-browser-notify-panel", html=False)
        self.assertContains(status_response, "data-browser-notify-button", html=False)
        self.assertContains(status_response, "<svg", html=False)

        self.assertEqual(receipt_response.status_code, 200)
        self.assertContains(receipt_response, "Клиентский чек")
        self.assertContains(receipt_response, payment.number)
        self.assertContains(receipt_response, order.order_number)
        self.assertContains(receipt_response, "Короткие ссылки")
        self.assertContains(receipt_response, "data-receipt-tracker", html=False)
        self.assertContains(receipt_response, "data-ws-path", html=False)
        self.assertContains(receipt_response, "<svg", html=False)

    def test_public_order_status_live_endpoint_returns_current_state(self):
        self.client.post(
            reverse("home"),
            {
                "customer_name": "Олег",
                "phone": "+79990000003",
                "comment": "",
                f"item_{self.item.pk}": "1",
            },
        )
        order = CustomerOrder.objects.get(customer_name="Олег")
        transition_order_status(order, CustomerOrder.Status.PREPARING, actor=None)
        order.refresh_from_db()

        response = self.client.get(
            reverse("public_order_status_live"),
            {"number": order.order_number},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["order"]["order_number"], order.order_number)
        self.assertEqual(payload["order"]["status"], CustomerOrder.Status.PREPARING)
        self.assertEqual(payload["order"]["status_label"], CustomerOrder.Status.PREPARING.label)
        self.assertEqual(payload["order"]["headline"], "Заказ готовится")
        self.assertFalse(payload["order"]["final_state"])
        self.assertEqual(payload["order"]["action"]["theme"], "brand")
        self.assertEqual(payload["order"]["action"]["title"], "Ожидайте вызова на выдачу")
        self.assertEqual(payload["order"]["steps"][0]["label"], "Оплачен")
        self.assertTrue(payload["order"]["steps"][1]["done"])
        self.assertIsNone(payload["order"]["attention"])
        self.assertEqual(
            payload["order"]["payment_meta"]["latest_charge"]["number"],
            OrderPayment.objects.get(order=order, operation_type=OrderPayment.OperationType.CHARGE).number,
        )
        self.assertTrue(payload["order"]["payment_meta"]["receipt_available"])

    def test_public_order_status_live_endpoint_returns_ready_attention(self):
        self.client.post(
            reverse("home"),
            {
                "customer_name": "Лена",
                "phone": "+79990000004",
                "comment": "",
                f"item_{self.item.pk}": "1",
            },
        )
        order = CustomerOrder.objects.get(customer_name="Лена")
        transition_order_status(order, CustomerOrder.Status.PREPARING, actor=None)
        transition_order_status(order, CustomerOrder.Status.READY, actor=None)
        order.refresh_from_db()

        response = self.client.get(
            reverse("public_order_status_live"),
            {"number": order.order_number},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()["order"]
        self.assertEqual(payload["status"], CustomerOrder.Status.READY)
        self.assertEqual(payload["attention"]["kind"], "ready")
        self.assertEqual(payload["attention"]["title"], "Заказ готов")
        self.assertTrue(payload["attention"]["highlight"])

    def test_public_order_status_live_endpoint_returns_refund_payment_meta(self):
        self.client.post(
            reverse("home"),
            {
                "customer_name": "Саша",
                "phone": "+79990000007",
                "comment": "Позвонить при готовности",
                f"item_{self.item.pk}": "1",
            },
        )
        order = CustomerOrder.objects.get(customer_name="Саша")
        refund = process_order_refund(order, actor=None, note="Клиент отказался")

        response = self.client.get(
            reverse("public_order_status_live"),
            {"number": order.order_number},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()["order"]
        self.assertEqual(payload["payment_status"], CustomerOrder.PaymentStatus.REFUNDED)
        self.assertEqual(payload["payment_meta"]["comment"], "Позвонить при готовности")
        self.assertEqual(payload["payment_meta"]["latest_refund"]["number"], refund.number)
        self.assertEqual(
            payload["payment_meta"]["latest_charge"]["number"],
            OrderPayment.objects.get(order=order, operation_type=OrderPayment.OperationType.CHARGE).number,
        )

    def test_public_order_receipt_page_renders_refund_notice(self):
        self.client.post(
            reverse("home"),
            {
                "customer_name": "Денис",
                "phone": "+79990000008",
                "comment": "",
                f"item_{self.item.pk}": "1",
            },
        )
        order = CustomerOrder.objects.get(customer_name="Денис")
        refund = process_order_refund(order, actor=None, note="Возврат по клиенту")

        response = self.client.get(reverse("public_order_receipt_short", args=[order.order_number]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Возврат по заказу")
        self.assertContains(response, refund.number)
        self.assertContains(response, "Статус оплаты")

    def test_public_order_status_websocket_receives_status_payload(self):
        self.client.post(
            reverse("home"),
            {
                "customer_name": "Павел",
                "phone": "+79990000006",
                "comment": "",
                f"item_{self.item.pk}": "1",
            },
        )
        order = CustomerOrder.objects.get(customer_name="Павел")
        communicator = WebsocketCommunicator(
            application,
            f"/ws/orders/status/{order.order_number}/",
            headers=[
                (b"host", b"localhost"),
                (b"origin", b"http://localhost"),
            ],
        )

        async def scenario():
            connected, _ = await communicator.connect()
            self.assertTrue(connected)
            initial_message = await communicator.receive_json_from(timeout=1)
            self.assertEqual(initial_message["kind"], "order-status")
            self.assertTrue(initial_message["ok"])
            self.assertEqual(initial_message["order"]["order_number"], order.order_number)
            self.assertEqual(initial_message["order"]["status"], CustomerOrder.Status.PAID)
            self.assertTrue(initial_message["order"]["payment_meta"]["receipt_available"])
            self.assertIsNotNone(initial_message["order"]["payment_meta"]["latest_charge"])

            def trigger_status_change():
                with self.captureOnCommitCallbacks(execute=True):
                    transition_order_status(
                        order,
                        CustomerOrder.Status.PREPARING,
                        actor=None,
                    )

            await sync_to_async(trigger_status_change, thread_sensitive=True)()

            refresh_message = await communicator.receive_json_from(timeout=1)
            self.assertEqual(refresh_message["kind"], "order-status")
            self.assertTrue(refresh_message["ok"])
            self.assertEqual(refresh_message["order"]["order_number"], order.order_number)
            self.assertEqual(refresh_message["order"]["status"], CustomerOrder.Status.PREPARING)
            self.assertEqual(refresh_message["order"]["headline"], "Заказ готовится")
            await communicator.disconnect()

        async_to_sync(scenario)()

    def test_public_order_status_stream_returns_sse_event(self):
        self.client.post(
            reverse("home"),
            {
                "customer_name": "Никита",
                "phone": "+79990000005",
                "comment": "",
                f"item_{self.item.pk}": "1",
            },
        )
        order = CustomerOrder.objects.get(customer_name="Никита")
        transition_order_status(order, CustomerOrder.Status.PREPARING, actor=None)

        response = self.client.get(
            reverse("public_order_status_stream"),
            {"number": order.order_number},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/event-stream")
        first_chunk = next(response.streaming_content)
        if isinstance(first_chunk, bytes):
            first_chunk = first_chunk.decode("utf-8")
        self.assertIn("event: order-status", first_chunk)
        self.assertIn(order.order_number, first_chunk)
        self.assertIn('"ok": true', first_chunk)
        response.close()
