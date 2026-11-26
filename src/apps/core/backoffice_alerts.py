from collections import Counter
from datetime import timedelta
from decimal import Decimal

from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from apps.core.models import BackofficeAlertAcknowledgement, ShiftClosure, ShiftSession
from apps.inventory.models import Ingredient, StockBatch
from apps.staff.access import get_user_role
from apps.staff.models import EmployeeProfile

ZERO = Decimal("0.00")
MANAGEMENT_ALERT_ROLES = {
    EmployeeProfile.Role.DIRECTOR,
    EmployeeProfile.Role.OPERATIONS_MANAGER,
    EmployeeProfile.Role.MANAGER,
}
PRODUCTION_ALERT_ROLES = MANAGEMENT_ALERT_ROLES | {EmployeeProfile.Role.BARISTA}
SERVICE_ALERT_ROLES = PRODUCTION_ALERT_ROLES | {EmployeeProfile.Role.WAITER}
SEVERITY_LABELS = {
    "urgent": "срочно",
    "warning": "внимание",
    "info": "инфо",
}
HISTORY_STATE_LABELS = {
    "active": "сигнал еще активен",
    "resolved": "сигнал устранен",
}
ALERT_TITLES = {
    "critical_stock": "Критический остаток ингредиентов",
    "expired_batches": "Есть просроченные партии",
    "low_stock": "Минимальные остатки требуют пополнения",
    "stale_shifts": "Открытые смены висят слишком долго",
    "problem_shift_closures": "Последние закрытия смен требуют проверки",
}


def _summarize_names(values, *, limit=3):
    names = [str(value) for value in values[:limit]]
    if len(values) > limit:
        names.append(f"и еще {len(values) - limit}")
    return ", ".join(names)


def _fingerprint(prefix, values):
    normalized_values = [str(value) for value in values if value not in (None, "")]
    suffix = "-".join(normalized_values) if normalized_values else "none"
    return f"{prefix}:{suffix}"


def _user_can_view_alert(user, visible_roles):
    if getattr(user, "is_superuser", False):
        return True
    return get_user_role(user) in visible_roles


def _base_alert(*, key, fingerprint, severity, title, description, action_label, action_url, visible_roles):
    return {
        "key": key,
        "fingerprint": fingerprint,
        "severity": severity,
        "severity_label": SEVERITY_LABELS.get(severity, severity),
        "title": title,
        "description": description,
        "action_label": action_label,
        "action_url": action_url,
        "visible_roles": visible_roles,
    }


def alert_title(alert_key):
    return ALERT_TITLES.get(alert_key, alert_key.replace("_", " ").strip().title())


def _search_tokens(query):
    return [token for token in str(query or "").lower().split() if token]


def _matches_search(tokens, *values):
    if not tokens:
        return True
    haystack = " ".join(str(value).lower() for value in values if value not in (None, ""))
    return all(token in haystack for token in tokens)


def _filter_alert_rows(alerts, *, query="", severity=""):
    tokens = _search_tokens(query)
    return [
        alert
        for alert in alerts
        if (not severity or alert["severity"] == severity)
        and _matches_search(
            tokens,
            alert.get("title"),
            alert.get("description"),
            alert.get("key"),
            alert.get("fingerprint"),
            alert.get("severity_label"),
        )
    ]


def _filter_history_rows(rows, *, query="", severity="", history_state=""):
    tokens = _search_tokens(query)
    filtered_rows = []
    for row in rows:
        if severity and row["severity"] != severity:
            continue
        if history_state == "active" and not row["is_active_now"]:
            continue
        if history_state == "resolved" and row["is_active_now"]:
            continue
        if not _matches_search(
            tokens,
            row.get("title"),
            row.get("description"),
            row.get("alert_key"),
            row.get("fingerprint"),
            row.get("status_label"),
            row.get("severity_label"),
        ):
            continue
        filtered_rows.append(row)
    return filtered_rows


def _filter_recurrent_rows(rows, *, query="", severity="", history_state=""):
    tokens = _search_tokens(query)
    filtered_rows = []
    for row in rows:
        if severity and row["severity"] != severity:
            continue
        if history_state == "active" and not row["is_active_now"]:
            continue
        if history_state == "resolved" and row["is_active_now"]:
            continue
        if not _matches_search(
            tokens,
            row.get("title"),
            row.get("key"),
            row.get("status_label"),
            row.get("severity_label"),
        ):
            continue
        filtered_rows.append(row)
    return filtered_rows


def _build_visible_alerts(user):
    today = timezone.localdate()
    now = timezone.now()
    ingredients = list(Ingredient.objects.filter(is_active=True).prefetch_related("batches").order_by("name"))
    critical_ingredients = [ingredient for ingredient in ingredients if ingredient.available_quantity <= ZERO]
    low_stock_ingredients = [
        ingredient
        for ingredient in ingredients
        if ingredient.available_quantity > ZERO and ingredient.available_quantity <= ingredient.min_stock_level
    ]
    expired_batches = list(
        StockBatch.objects.select_related("ingredient")
        .filter(quantity_remaining__gt=0, expires_at__lt=today)
        .order_by("expires_at", "ingredient__name")
    )
    stale_active_shifts = list(
        ShiftSession.objects.filter(
            status=ShiftSession.Status.OPEN,
            started_at__lt=now - timedelta(hours=16),
        )
        .order_by("started_at", "id")
    )
    recent_problem_closures = list(
        ShiftClosure.objects.filter(
            Q(cash_variance_amount__lt=ZERO)
            | Q(cash_variance_amount__gt=ZERO)
            | Q(pending_payment_orders_count__gt=0)
            | Q(stocktake_discrepancy_lines_count__gt=0)
        )
        .order_by("-closed_at", "-id")[:3]
    )

    alerts = []
    if critical_ingredients:
        alerts.append(
            _base_alert(
                key="critical_stock",
                fingerprint=_fingerprint("ingredient", [ingredient.pk for ingredient in critical_ingredients]),
                severity="urgent",
                title="Критический остаток ингредиентов",
                description=(
                    f"Полностью закончились {len(critical_ingredients)} ингредиентов: "
                    f"{_summarize_names([ingredient.name for ingredient in critical_ingredients])}."
                ),
                action_label="Открыть склад",
                action_url=reverse("backoffice_inventory"),
                visible_roles=SERVICE_ALERT_ROLES,
            )
        )
    if expired_batches:
        alerts.append(
            _base_alert(
                key="expired_batches",
                fingerprint=_fingerprint("batch", [batch.pk for batch in expired_batches]),
                severity="urgent",
                title="Есть просроченные партии",
                description=(
                    f"Найдено {len(expired_batches)} партий с истекшим сроком. "
                    f"Проверь склад и списание: "
                    f"{_summarize_names([batch.ingredient.name for batch in expired_batches])}."
                ),
                action_label="Проверить партии",
                action_url=reverse("backoffice_inventory"),
                visible_roles=PRODUCTION_ALERT_ROLES,
            )
        )
    if low_stock_ingredients:
        alerts.append(
            _base_alert(
                key="low_stock",
                fingerprint=_fingerprint("ingredient", [ingredient.pk for ingredient in low_stock_ingredients]),
                severity="warning",
                title="Минимальные остатки требуют пополнения",
                description=(
                    f"Ниже порога находятся {len(low_stock_ingredients)} ингредиентов: "
                    f"{_summarize_names([ingredient.name for ingredient in low_stock_ingredients])}."
                ),
                action_label="Перейти в закупки",
                action_url=reverse("backoffice_procurement"),
                visible_roles=MANAGEMENT_ALERT_ROLES,
            )
        )
    if stale_active_shifts:
        alerts.append(
            _base_alert(
                key="stale_shifts",
                fingerprint=_fingerprint("shift", [shift.pk for shift in stale_active_shifts]),
                severity="warning",
                title="Открытые смены висят слишком долго",
                description=(
                    f"Есть {len(stale_active_shifts)} смен, открытых более 16 часов: "
                    f"{_summarize_names([shift.number for shift in stale_active_shifts])}."
                ),
                action_label="Проверить смены",
                action_url=reverse("backoffice_shift_open"),
                visible_roles=MANAGEMENT_ALERT_ROLES,
            )
        )
    if recent_problem_closures:
        latest_closure = recent_problem_closures[0]
        issues = []
        if latest_closure.cash_variance_amount != ZERO:
            issues.append(f"кассовое расхождение {latest_closure.cash_variance_amount} ₽")
        if latest_closure.pending_payment_orders_count:
            issues.append(f"неоплаченных заказов {latest_closure.pending_payment_orders_count}")
        if latest_closure.stocktake_discrepancy_lines_count:
            issues.append(f"строк расхождения {latest_closure.stocktake_discrepancy_lines_count}")
        alerts.append(
            _base_alert(
                key="problem_shift_closures",
                fingerprint=_fingerprint("closure", [closure.pk for closure in recent_problem_closures]),
                severity="urgent" if latest_closure.cash_variance_amount != ZERO else "warning",
                title="Последние закрытия смен требуют проверки",
                description=(
                    f"Смена {latest_closure.number}: {', '.join(issues)}."
                    if issues
                    else f"Смена {latest_closure.number} завершилась с отклонениями."
                ),
                action_label="Открыть закрытие смен",
                action_url=reverse("backoffice_shift_close"),
                visible_roles=MANAGEMENT_ALERT_ROLES,
            )
        )

    visible_alerts = [alert for alert in alerts if _user_can_view_alert(user, alert["visible_roles"])]
    for alert in visible_alerts:
        alert["ack_url"] = reverse("backoffice_notification_acknowledge")
    return visible_alerts


def _acknowledged_pairs_for_user(user, alerts):
    if not getattr(user, "is_authenticated", False) or not alerts:
        return set()
    return set(
        BackofficeAlertAcknowledgement.objects.filter(
            user=user,
            alert_key__in=[alert["key"] for alert in alerts],
            fingerprint__in=[alert["fingerprint"] for alert in alerts],
        ).values_list("alert_key", "fingerprint")
    )


def build_backoffice_alerts_context(user, *, include_acknowledged=False):
    alerts = _build_visible_alerts(user)
    if not include_acknowledged:
        acknowledged_pairs = _acknowledged_pairs_for_user(user, alerts)
        alerts = [
            alert
            for alert in alerts
            if (alert["key"], alert["fingerprint"]) not in acknowledged_pairs
        ]

    return {
        "backoffice_alerts": alerts,
        "backoffice_alerts_count": len(alerts),
        "backoffice_alerts_has_items": bool(alerts),
        "backoffice_alerts_live_url": reverse("backoffice_notifications_live"),
        "backoffice_alerts_ws_path": "/ws/backoffice/alerts/",
        "backoffice_alerts_generated_at": timezone.localtime(),
    }


def build_backoffice_notifications_center_context(user, *, query="", severity="", history_state=""):
    visible_alerts = _build_visible_alerts(user)
    acknowledged_pairs = _acknowledged_pairs_for_user(user, visible_alerts)
    current_alerts = [
        alert for alert in visible_alerts if (alert["key"], alert["fingerprint"]) not in acknowledged_pairs
    ]
    hidden_current_alerts = [
        alert for alert in visible_alerts if (alert["key"], alert["fingerprint"]) in acknowledged_pairs
    ]
    current_pairs = {
        (alert["key"], alert["fingerprint"]): alert
        for alert in visible_alerts
    }
    acknowledgement_history = list(
        BackofficeAlertAcknowledgement.objects.filter(user=user)
        .order_by("-acknowledged_at", "-id")[:24]
    )
    alert_key_counts = Counter(ack.alert_key for ack in acknowledgement_history)
    recurrent_active_alerts = [
        {
            **alert,
            "ack_count": alert_key_counts.get(alert["key"], 0),
        }
        for alert in current_alerts
        if alert_key_counts.get(alert["key"], 0) > 0
    ]

    history_rows = []
    for acknowledgement in acknowledgement_history:
        current_alert = current_pairs.get((acknowledgement.alert_key, acknowledgement.fingerprint))
        history_rows.append(
            {
                "alert_key": acknowledgement.alert_key,
                "title": current_alert["title"] if current_alert else alert_title(acknowledgement.alert_key),
                "fingerprint": acknowledgement.fingerprint,
                "acknowledged_at": acknowledgement.acknowledged_at,
                "is_active_now": current_alert is not None,
                "status_label": "Сигнал еще активен" if current_alert is not None else "Сигнал устранен",
                "severity": current_alert["severity"] if current_alert is not None else "info",
                "severity_label": current_alert["severity_label"] if current_alert is not None else SEVERITY_LABELS["info"],
                "description": current_alert["description"] if current_alert is not None else "",
                "repeat_count": alert_key_counts.get(acknowledgement.alert_key, 0),
            }
        )

    current_alerts_by_key = {alert["key"]: alert for alert in visible_alerts}
    recurrent_alerts = [
        {
            "key": alert_key,
            "title": alert_title(alert_key),
            "ack_count": count,
            "is_active_now": alert_key in current_alerts_by_key,
            "status_label": "Сигнал еще активен" if alert_key in current_alerts_by_key else "Сигнал устранен",
            "severity": current_alerts_by_key.get(alert_key, {}).get("severity", "info"),
            "severity_label": current_alerts_by_key.get(alert_key, {}).get("severity_label", SEVERITY_LABELS["info"]),
        }
        for alert_key, count in alert_key_counts.items()
        if count > 1
    ]
    recurrent_alerts.sort(key=lambda item: (-item["ack_count"], item["title"]))

    current_alerts = _filter_alert_rows(current_alerts, query=query, severity=severity)
    hidden_current_alerts = _filter_alert_rows(hidden_current_alerts, query=query, severity=severity)
    recurrent_active_alerts = _filter_alert_rows(recurrent_active_alerts, query=query, severity=severity)
    recurrent_alerts = _filter_recurrent_rows(
        recurrent_alerts,
        query=query,
        severity=severity,
        history_state=history_state,
    )
    history_rows = _filter_history_rows(
        history_rows,
        query=query,
        severity=severity,
        history_state=history_state,
    )

    return {
        "current_alerts": current_alerts,
        "hidden_current_alerts": hidden_current_alerts,
        "recurrent_active_alerts": recurrent_active_alerts,
        "recurrent_alerts": recurrent_alerts,
        "acknowledgement_history": history_rows,
        "notifications_summary": {
            "current_count": len(current_alerts),
            "hidden_count": len(hidden_current_alerts),
            "recurrent_count": len(recurrent_active_alerts),
            "history_count": len(history_rows),
        },
        "notification_filters": {
            "query": query,
            "severity": severity,
            "severity_label": SEVERITY_LABELS.get(severity, severity),
            "history_state": history_state,
            "history_state_label": HISTORY_STATE_LABELS.get(history_state, history_state),
            "is_active": any([query, severity, history_state]),
        },
        "backoffice_notifications_live_url": reverse("backoffice_notifications_center_live"),
        "backoffice_notifications_ws_path": "/ws/backoffice/alerts/",
        "backoffice_notifications_generated_at": timezone.localtime(),
    }
