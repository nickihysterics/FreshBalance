from datetime import timedelta
from decimal import Decimal

from django import forms
from django.contrib.auth import get_user_model
from django.utils import timezone

from apps.core.models import ShiftCashOperation, ShiftSession
from apps.inventory.models import StocktakeSession
from apps.orders.models import CustomerOrder
from apps.staff.access import get_role_label

FIELD_CLASS = (
    "w-full rounded-2xl border border-stone-300/70 bg-white px-4 py-3 text-sm text-ink-900 "
    "shadow-sm outline-none transition focus:border-brand-500"
)


class StaffChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        role_label = get_role_label(obj)
        if role_label:
            return f"{obj.get_username()} • {role_label}"
        return obj.get_username()


class StaffMultipleChoiceField(forms.ModelMultipleChoiceField):
    def label_from_instance(self, obj):
        role_label = get_role_label(obj)
        if role_label:
            return f"{obj.get_username()} • {role_label}"
        return obj.get_username()


class ReportFilterForm(forms.Form):
    date_from = forms.DateField(
        label="С",
        widget=forms.DateInput(attrs={"class": FIELD_CLASS, "type": "date"}),
    )
    date_to = forms.DateField(
        label="По",
        widget=forms.DateInput(attrs={"class": FIELD_CLASS, "type": "date"}),
    )
    source = forms.ChoiceField(
        required=False,
        label="Источник заказа",
        choices=[("", "Все источники"), *CustomerOrder.Source.choices],
        widget=forms.Select(attrs={"class": FIELD_CLASS}),
    )
    payment_method = forms.ChoiceField(
        required=False,
        label="Способ оплаты",
        choices=[("", "Все способы"), *CustomerOrder.PaymentMethod.choices],
        widget=forms.Select(attrs={"class": FIELD_CLASS}),
    )
    payment_scope = forms.ChoiceField(
        required=False,
        label="Контур оплаты",
        choices=[
            ("", "Все операции"),
            ("paid", "Только оплаты"),
            ("refunded", "Только возвраты"),
        ],
        widget=forms.Select(attrs={"class": FIELD_CLASS}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        today = timezone.localdate()
        self.fields["date_from"].initial = today - timedelta(days=6)
        self.fields["date_to"].initial = today

    def clean(self):
        cleaned_data = super().clean()
        date_from = cleaned_data.get("date_from")
        date_to = cleaned_data.get("date_to")

        if date_from and date_to and date_from > date_to:
            raise forms.ValidationError("Начальная дата не может быть позже конечной.")

        return cleaned_data


class NotificationCenterFilterForm(forms.Form):
    query = forms.CharField(
        required=False,
        label="Поиск",
        widget=forms.TextInput(
            attrs={
                "class": FIELD_CLASS,
                "placeholder": "Например, критический остаток или ingredient:12",
            }
        ),
    )
    severity = forms.ChoiceField(
        required=False,
        label="Срочность",
        choices=[
            ("", "Любая"),
            ("urgent", "Срочно"),
            ("warning", "Внимание"),
            ("info", "Инфо"),
        ],
        widget=forms.Select(attrs={"class": FIELD_CLASS}),
    )
    history_state = forms.ChoiceField(
        required=False,
        label="Статус в истории",
        choices=[
            ("", "Все записи"),
            ("active", "Сигнал еще активен"),
            ("resolved", "Сигнал устранен"),
        ],
        widget=forms.Select(attrs={"class": FIELD_CLASS}),
    )


class NotificationPresetForm(forms.Form):
    name = forms.CharField(
        label="Имя пресета",
        max_length=80,
        widget=forms.TextInput(
            attrs={
                "class": FIELD_CLASS,
                "placeholder": "Например, критические сигналы менеджера",
            }
        ),
    )


class ShiftOpenForm(forms.Form):
    started_at = forms.DateTimeField(
        label="Начало смены",
        widget=forms.DateTimeInput(
            attrs={"class": FIELD_CLASS, "type": "datetime-local"},
            format="%Y-%m-%dT%H:%M",
        ),
        input_formats=["%Y-%m-%dT%H:%M"],
    )
    opening_cash_amount = forms.DecimalField(
        label="Стартовый остаток кассы",
        min_value=Decimal("0.00"),
        decimal_places=2,
        max_digits=10,
        widget=forms.NumberInput(
            attrs={
                "class": FIELD_CLASS,
                "step": "0.01",
                "placeholder": "Например, 1500.00",
            }
        ),
    )
    assigned_staff = StaffMultipleChoiceField(
        queryset=get_user_model().objects.none(),
        required=False,
        label="Состав смены",
        widget=forms.SelectMultiple(attrs={"class": f"{FIELD_CLASS} min-h-52"}),
    )
    comment = forms.CharField(
        required=False,
        label="Комментарий",
        widget=forms.Textarea(
            attrs={
                "class": FIELD_CLASS,
                "rows": 3,
                "placeholder": "Например, утренняя смена после приемки поставки",
            }
        ),
    )

    def __init__(self, *args, staff_queryset=None, initial_opened_by=None, **kwargs):
        super().__init__(*args, **kwargs)
        now = timezone.localtime().replace(second=0, microsecond=0)
        self.fields["started_at"].initial = now.strftime("%Y-%m-%dT%H:%M")
        self.fields["opening_cash_amount"].initial = "0.00"
        staff_queryset = staff_queryset if staff_queryset is not None else get_user_model().objects.none()
        self.fields["assigned_staff"].queryset = staff_queryset
        if initial_opened_by and not self.is_bound:
            self.fields["assigned_staff"].initial = [initial_opened_by.pk]

    def clean(self):
        cleaned_data = super().clean()
        started_at = cleaned_data.get("started_at")
        if started_at and started_at > timezone.now() + timedelta(minutes=5):
            raise forms.ValidationError("Начало смены не может быть значительно позже текущего времени.")
        return cleaned_data


class ShiftCashOperationForm(forms.Form):
    shift_session = forms.ModelChoiceField(
        queryset=ShiftSession.objects.none(),
        label="Смена",
        widget=forms.Select(attrs={"class": FIELD_CLASS}),
    )
    operation_type = forms.ChoiceField(
        label="Тип операции",
        choices=ShiftCashOperation.OperationType.choices,
        widget=forms.Select(attrs={"class": FIELD_CLASS}),
    )
    amount = forms.DecimalField(
        label="Сумма",
        min_value=Decimal("0.01"),
        decimal_places=2,
        max_digits=10,
        widget=forms.NumberInput(
            attrs={
                "class": FIELD_CLASS,
                "step": "0.01",
                "placeholder": "Например, 500.00",
            }
        ),
    )
    note = forms.CharField(
        required=False,
        label="Комментарий",
        widget=forms.Textarea(
            attrs={
                "class": FIELD_CLASS,
                "rows": 3,
                "placeholder": "Например, размен для старта смены или изъятие в сейф",
            }
        ),
    )

    def __init__(self, *args, shift_queryset=None, **kwargs):
        super().__init__(*args, **kwargs)
        shift_queryset = shift_queryset if shift_queryset is not None else ShiftSession.objects.none()
        self.fields["shift_session"].queryset = shift_queryset
        if shift_queryset.exists() and not self.is_bound:
            self.fields["shift_session"].initial = shift_queryset.first()


class ShiftCloseForm(forms.Form):
    shift_session = forms.ModelChoiceField(
        queryset=ShiftSession.objects.none(),
        label="Открытая смена",
        widget=forms.Select(attrs={"class": FIELD_CLASS}),
    )
    started_at = forms.DateTimeField(
        label="Начало смены",
        widget=forms.DateTimeInput(
            attrs={"class": FIELD_CLASS, "type": "datetime-local", "readonly": "readonly"},
            format="%Y-%m-%dT%H:%M",
        ),
        input_formats=["%Y-%m-%dT%H:%M"],
        required=False,
    )
    closed_at = forms.DateTimeField(
        label="Конец смены",
        widget=forms.DateTimeInput(
            attrs={"class": FIELD_CLASS, "type": "datetime-local"},
            format="%Y-%m-%dT%H:%M",
        ),
        input_formats=["%Y-%m-%dT%H:%M"],
    )
    actual_cash_amount = forms.DecimalField(
        label="Фактический остаток кассы",
        min_value=Decimal("0.00"),
        decimal_places=2,
        max_digits=10,
        widget=forms.NumberInput(
            attrs={
                "class": FIELD_CLASS,
                "step": "0.01",
                "placeholder": "Например, 4120.00",
            }
        ),
    )
    stocktake_session = forms.ModelChoiceField(
        queryset=StocktakeSession.objects.none(),
        label="Итоговая инвентаризация",
        widget=forms.Select(attrs={"class": FIELD_CLASS}),
    )
    comment = forms.CharField(
        required=False,
        label="Комментарий",
        widget=forms.Textarea(
            attrs={
                "class": FIELD_CLASS,
                "rows": 3,
                "placeholder": "Например, смена закрыта после вечерней инвентаризации",
            }
        ),
    )

    def __init__(self, *args, shift_queryset=None, stocktake_queryset=None, **kwargs):
        super().__init__(*args, **kwargs)
        now = timezone.localtime().replace(second=0, microsecond=0)
        shift_queryset = shift_queryset if shift_queryset is not None else ShiftSession.objects.none()
        self.fields["shift_session"].queryset = shift_queryset
        if shift_queryset.exists() and not self.is_bound:
            self.fields["shift_session"].initial = shift_queryset.first()
        self.fields["closed_at"].initial = now.strftime("%Y-%m-%dT%H:%M")
        selected_shift = None
        if shift_queryset.exists():
            if self.is_bound:
                raw_shift_id = self.data.get("shift_session")
                selected_shift = shift_queryset.filter(pk=raw_shift_id).first() if raw_shift_id else None
            if selected_shift is None:
                selected_shift = shift_queryset.first()
        if selected_shift is not None:
            self.fields["started_at"].initial = timezone.localtime(selected_shift.started_at).strftime(
                "%Y-%m-%dT%H:%M"
            )
        queryset = stocktake_queryset if stocktake_queryset is not None else StocktakeSession.objects.none()
        self.fields["stocktake_session"].queryset = queryset
        if queryset.exists() and not self.is_bound:
            self.fields["stocktake_session"].initial = queryset.first()

    def clean(self):
        cleaned_data = super().clean()
        shift_session = cleaned_data.get("shift_session")
        started_at = cleaned_data.get("started_at")
        closed_at = cleaned_data.get("closed_at")
        stocktake_session = cleaned_data.get("stocktake_session")

        if shift_session:
            cleaned_data["started_at"] = shift_session.started_at
            started_at = shift_session.started_at

        if started_at and closed_at and started_at >= closed_at:
            raise forms.ValidationError("Начало смены должно быть раньше времени закрытия.")

        if stocktake_session and started_at and closed_at:
            applied_at = timezone.localtime(stocktake_session.applied_at)
            if applied_at < started_at or applied_at > closed_at:
                self.add_error(
                    "stocktake_session",
                    "Инвентаризация должна попадать в период закрываемой смены.",
                )

        return cleaned_data
