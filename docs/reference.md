# Справочник приложения

## Маршруты

Пути относительно корня. Параметры в угловых скобках заменяются значениями. Стандартные страницы администрирования и отладочные маршруты опущены. Имена нужны для Django reverse().

Путь | Имя
---|---
`/staff/login/` | `staff_login`
`/staff/logout/` | `staff_logout`
`/` | `home`
`/orders/status/` | `public_order_status`
`/orders/status/live/` | `public_order_status_live`
`/orders/status/stream/` | `public_order_status_stream`
`/orders/receipt/` | `public_order_receipt`
`/o/<str:order_number>/` | `public_order_status_short`
`/o/<str:order_number>/receipt/` | `public_order_receipt_short`
`/backoffice/` | `backoffice`
`/backoffice/live/` | `backoffice_live`
`/backoffice/notifications/` | `backoffice_notifications`
`/backoffice/notifications/live/` | `backoffice_notifications_live`
`/backoffice/notifications/center-live/` | `backoffice_notifications_center_live`
`/backoffice/notifications/ack/` | `backoffice_notification_acknowledge`
`/backoffice/notifications/ack-filtered/` | `backoffice_notifications_acknowledge_filtered`
`/backoffice/notifications/presets/save/` | `backoffice_notification_preset_save`
`/backoffice/notifications/presets/<int:preset_id>/delete/` | `backoffice_notification_preset_delete`
`/backoffice/menu/` | `backoffice_menu`
`/backoffice/inventory/` | `backoffice_inventory`
`/backoffice/inventory/live/` | `backoffice_inventory_live`
`/backoffice/shift-open/` | `backoffice_shift_open`
`/backoffice/shift-open/live/` | `backoffice_shift_open_live`
`/backoffice/shift-close/` | `backoffice_shift_close`
`/backoffice/shift-close/live/` | `backoffice_shift_close_live`
`/backoffice/shift-close/<int:closure_id>/print/` | `backoffice_shift_close_print`
`/backoffice/stocktake/` | `backoffice_stocktake`
`/backoffice/stocktake/live/` | `backoffice_stocktake_live`
`/backoffice/reports/` | `backoffice_reports`
`/backoffice/reports/live/` | `backoffice_reports_live`
`/backoffice/procurement/` | `backoffice_procurement`
`/backoffice/procurement/live/` | `backoffice_procurement_live`
`/backoffice/orders/new/` | `backoffice_order_create`
`/backoffice/orders/live/` | `backoffice_order_create_live`
`/backoffice/orders/<int:order_id>/cancel/` | `backoffice_order_cancel`
`/backoffice/order-items/<int:item_id>/cancel/` | `backoffice_order_item_cancel`
`/backoffice/orders/<int:order_id>/payment/` | `backoffice_order_payment`
`/backoffice/orders/<int:order_id>/refund/` | `backoffice_order_refund`
`/backoffice/order-items/<int:item_id>/refund/` | `backoffice_order_item_refund`
`/backoffice/payments/<int:payment_id>/receipt/` | `backoffice_payment_receipt`
`/backoffice/orders/<int:order_id>/print/` | `backoffice_order_print`
`/backoffice/orders/<int:order_id>/kitchen-ticket/` | `backoffice_kitchen_ticket`
`/backoffice/kitchen/` | `backoffice_kitchen`
`/backoffice/kitchen/live/` | `backoffice_kitchen_live`
`/backoffice/orders/<int:order_id>/status/` | `backoffice_order_status`
`/frontend-test/` | `frontend_test`
`/health/` | `health`
`/ready/` | `ready`

## Модель данных

Указаны поля ORM. Стрелка обозначает связанную модель, знак вопроса допускает NULL.

### core.ActionLog

Поле | Тип и связь
---|---
`id` | BigAutoField
`actor` | ForeignKey? → auth.User
`actor_name` | CharField
`actor_role` | CharField
`action_type` | CharField
`target_type` | CharField
`target_id` | PositiveIntegerField?
`target_repr` | CharField
`description` | TextField
`metadata` | JSONField
`created_at` | DateTimeField

### core.BackofficeAlertAcknowledgement

Поле | Тип и связь
---|---
`id` | BigAutoField
`user` | ForeignKey → auth.User
`alert_key` | CharField
`fingerprint` | CharField
`acknowledged_at` | DateTimeField

### core.BackofficeNotificationPreset

Поле | Тип и связь
---|---
`id` | BigAutoField
`user` | ForeignKey → auth.User
`name` | CharField
`query` | CharField
`severity` | CharField
`history_state` | CharField
`created_at` | DateTimeField
`updated_at` | DateTimeField

### core.ShiftSession

Поле | Тип и связь
---|---
`id` | BigAutoField
`number` | CharField
`status` | CharField
`opened_by` | ForeignKey? → auth.User
`opened_by_name` | CharField
`opened_by_role` | CharField
`assigned_staff_summary` | JSONField
`started_at` | DateTimeField
`closed_at` | DateTimeField?
`opening_cash_amount` | DecimalField
`comment` | TextField
`created_at` | DateTimeField
`assigned_staff` | ManyToManyField → auth.User

### core.ShiftCashOperation

Поле | Тип и связь
---|---
`id` | BigAutoField
`shift_session` | ForeignKey → core.ShiftSession
`operation_type` | CharField
`amount` | DecimalField
`note` | TextField
`created_by` | ForeignKey? → auth.User
`created_at` | DateTimeField

### core.ShiftClosure

Поле | Тип и связь
---|---
`id` | BigAutoField
`number` | CharField
`shift_session` | OneToOneField? → core.ShiftSession
`opened_by` | ForeignKey? → auth.User
`closed_by` | ForeignKey? → auth.User
`opened_by_name` | CharField
`opened_by_role` | CharField
`closed_by_name` | CharField
`closed_by_role` | CharField
`started_at` | DateTimeField
`closed_at` | DateTimeField
`stocktake_session` | OneToOneField? → inventory.StocktakeSession
`comment` | TextField
`opening_cash_amount` | DecimalField
`expected_cash_amount` | DecimalField
`actual_cash_amount` | DecimalField
`cash_variance_amount` | DecimalField
`orders_count` | PositiveIntegerField
`paid_orders_count` | PositiveIntegerField
`pending_payment_orders_count` | PositiveIntegerField
`refunded_orders_count` | PositiveIntegerField
`completed_orders_count` | PositiveIntegerField
`cancelled_orders_count` | PositiveIntegerField
`revenue_total` | DecimalField
`average_check` | DecimalField
`writeoff_events_count` | PositiveIntegerField
`stocktake_discrepancy_lines_count` | PositiveIntegerField
`top_menu_item_name` | CharField
`top_menu_item_quantity` | PositiveIntegerField
`source_summary` | JSONField
`payment_summary` | JSONField
`payment_method_summary` | JSONField
`cash_operation_summary` | JSONField
`cash_sales_total` | DecimalField
`cashless_sales_total` | DecimalField
`cash_refunds_total` | DecimalField
`cash_operations_total` | DecimalField
`assigned_staff_summary` | JSONField
`desk_staff_summary` | JSONField
`kitchen_staff_summary` | JSONField
`created_at` | DateTimeField

### staff.EmployeeProfile

Поле | Тип и связь
---|---
`id` | BigAutoField
`user` | OneToOneField → auth.User
`role` | CharField
`phone` | CharField
`hired_at` | DateField?
`is_active` | BooleanField
`notes` | TextField

### inventory.Ingredient

Поле | Тип и связь
---|---
`id` | BigAutoField
`name` | CharField
`unit` | CharField
`calories_per_100_units` | DecimalField
`proteins_per_100_units` | DecimalField
`fats_per_100_units` | DecimalField
`carbs_per_100_units` | DecimalField
`min_stock_level` | DecimalField
`shelf_life_days` | PositiveIntegerField
`is_active` | BooleanField
`notes` | TextField
`preferred_supplier` | ForeignKey? → inventory.Supplier

### inventory.Supplier

Поле | Тип и связь
---|---
`id` | BigAutoField
`name` | CharField
`contact_name` | CharField
`phone` | CharField
`email` | CharField
`lead_time_days` | PositiveIntegerField
`is_active` | BooleanField
`notes` | TextField

### inventory.StockBatch

Поле | Тип и связь
---|---
`id` | BigAutoField
`ingredient` | ForeignKey → inventory.Ingredient
`batch_code` | CharField
`supplier` | CharField
`quantity_received` | DecimalField
`quantity_remaining` | DecimalField
`received_at` | DateTimeField
`expires_at` | DateField
`notes` | TextField

### inventory.PurchaseOrder

Поле | Тип и связь
---|---
`id` | BigAutoField
`number` | CharField
`supplier` | ForeignKey → inventory.Supplier
`created_by` | ForeignKey? → auth.User
`status` | CharField
`expected_for` | DateField?
`comment` | TextField
`received_at` | DateTimeField?
`created_at` | DateTimeField
`updated_at` | DateTimeField

### inventory.PurchaseOrderItem

Поле | Тип и связь
---|---
`id` | BigAutoField
`purchase_order` | ForeignKey → inventory.PurchaseOrder
`ingredient` | ForeignKey → inventory.Ingredient
`quantity` | DecimalField

### inventory.StocktakeSession

Поле | Тип и связь
---|---
`id` | BigAutoField
`number` | CharField
`created_by` | ForeignKey? → auth.User
`status` | CharField
`is_shift_close` | BooleanField
`comment` | TextField
`applied_at` | DateTimeField
`created_at` | DateTimeField

### inventory.StocktakeLine

Поле | Тип и связь
---|---
`id` | BigAutoField
`session` | ForeignKey → inventory.StocktakeSession
`ingredient` | ForeignKey → inventory.Ingredient
`expected_quantity` | DecimalField
`actual_quantity` | DecimalField
`discrepancy_reason` | CharField
`note` | TextField

### inventory.StockMovement

Поле | Тип и связь
---|---
`id` | BigAutoField
`ingredient` | ForeignKey → inventory.Ingredient
`batch` | ForeignKey? → inventory.StockBatch
`order` | ForeignKey? → orders.CustomerOrder
`order_item` | ForeignKey? → orders.CustomerOrderItem
`created_by` | ForeignKey? → auth.User
`movement_type` | CharField
`quantity` | DecimalField
`note` | TextField
`created_at` | DateTimeField

### menu.MenuCategory

Поле | Тип и связь
---|---
`id` | BigAutoField
`name` | CharField
`description` | TextField
`sort_order` | PositiveIntegerField
`is_active` | BooleanField

### menu.MenuItem

Поле | Тип и связь
---|---
`id` | BigAutoField
`category` | ForeignKey → menu.MenuCategory
`name` | CharField
`description` | TextField
`price` | DecimalField
`output_weight` | DecimalField
`preparation_time_minutes` | PositiveIntegerField
`manual_stop_list` | BooleanField
`is_featured` | BooleanField
`is_published` | BooleanField
`sort_order` | PositiveIntegerField

### menu.RecipeItem

Поле | Тип и связь
---|---
`id` | BigAutoField
`menu_item` | ForeignKey → menu.MenuItem
`ingredient` | ForeignKey → inventory.Ingredient
`quantity` | DecimalField

### orders.CustomerOrder

Поле | Тип и связь
---|---
`id` | BigAutoField
`order_number` | CharField
`customer_name` | CharField
`phone` | CharField
`comment` | TextField
`source` | CharField
`status` | CharField
`payment_status` | CharField
`payment_method` | CharField
`total_amount` | DecimalField
`created_by` | ForeignKey? → auth.User
`kitchen_actor` | ForeignKey? → auth.User
`created_at` | DateTimeField
`updated_at` | DateTimeField
`paid_at` | DateTimeField?
`refunded_at` | DateTimeField?

### orders.OrderPayment

Поле | Тип и связь
---|---
`id` | BigAutoField
`number` | CharField
`order` | ForeignKey → orders.CustomerOrder
`payment_method` | CharField
`operation_type` | CharField
`amount` | DecimalField
`status` | CharField
`provider_code` | CharField
`external_reference` | CharField
`note` | TextField
`processed_by` | ForeignKey? → auth.User
`processed_at` | DateTimeField
`created_at` | DateTimeField

### orders.CustomerOrderItem

Поле | Тип и связь
---|---
`id` | BigAutoField
`order` | ForeignKey → orders.CustomerOrder
`menu_item` | ForeignKey → menu.MenuItem
`menu_item_name` | CharField
`quantity` | PositiveIntegerField
`cancelled_quantity` | PositiveIntegerField
`refunded_quantity` | PositiveIntegerField
`unit_price` | DecimalField
`line_total` | DecimalField
