from django import forms
from django.db import models

from apps.orders.models import CustomerOrder

FIELD_CLASS = (
    "w-full rounded-2xl border border-stone-300/70 bg-white/90 px-4 py-3 text-sm text-ink-900 "
    "shadow-sm outline-none transition focus:border-brand-500"
)
TEXTAREA_CLASS = (
    "w-full rounded-2xl border border-stone-300/70 bg-white/90 px-4 py-3 text-sm text-ink-900 "
    "shadow-sm outline-none transition focus:border-brand-500"
)


class PublicOrderForm(forms.Form):
    customer_name = forms.CharField(
        max_length=120,
        label="Имя",
        widget=forms.TextInput(
            attrs={
                "placeholder": "Например, Алина",
                "class": FIELD_CLASS,
            }
        ),
    )
    phone = forms.CharField(
        max_length=32,
        label="Телефон",
        widget=forms.TextInput(
            attrs={
                "placeholder": "+7 999 123-45-67",
                "class": FIELD_CLASS,
            }
        ),
    )
    comment = forms.CharField(
        required=False,
        label="Комментарий",
        widget=forms.Textarea(
            attrs={
                "rows": 3,
                "placeholder": "Например, без меда и с дополнительным протеином",
                "class": TEXTAREA_CLASS,
            }
        ),
    )


class BackofficeOrderForm(forms.Form):
    customer_name = forms.CharField(
        max_length=120,
        label="Гость",
        widget=forms.TextInput(
            attrs={
                "placeholder": "Например, Гость 7 столика",
                "class": FIELD_CLASS,
            }
        ),
    )
    phone = forms.CharField(
        max_length=32,
        required=False,
        label="Телефон",
        widget=forms.TextInput(
            attrs={
                "placeholder": "Можно оставить пустым",
                "class": FIELD_CLASS,
            }
        ),
    )
    comment = forms.CharField(
        required=False,
        label="Комментарий для кухни",
        widget=forms.Textarea(
            attrs={
                "rows": 3,
                "placeholder": "Например, без банана и подать через 10 минут",
                "class": TEXTAREA_CLASS,
            }
        ),
    )
    mark_as_paid = forms.BooleanField(
        required=False,
        initial=True,
        label="Оплата уже принята",
        widget=forms.CheckboxInput(
            attrs={
                "class": "h-4 w-4 rounded border-stone-300 text-brand-500 focus:ring-brand-500",
            }
        ),
    )
    payment_method = forms.ChoiceField(
        required=False,
        label="Способ оплаты",
        choices=[
            ("", "Выберите способ оплаты"),
            (CustomerOrder.PaymentMethod.CASH, CustomerOrder.PaymentMethod.CASH.label),
            (CustomerOrder.PaymentMethod.CARD, CustomerOrder.PaymentMethod.CARD.label),
            (CustomerOrder.PaymentMethod.SBP, CustomerOrder.PaymentMethod.SBP.label),
        ],
        widget=forms.Select(attrs={"class": FIELD_CLASS}),
    )

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get("mark_as_paid") and not cleaned_data.get("payment_method"):
            self.add_error("payment_method", "Укажите способ оплаты для оплаченного заказа.")
        return cleaned_data


class BackofficeOrderPaymentForm(forms.Form):
    class Outcome(models.TextChoices):
        CAPTURED = "captured", "Оплата прошла"
        DECLINED = "declined", "Банк отклонил"
        ERROR = "error", "Терминал недоступен"

    payment_method = forms.ChoiceField(
        label="Способ оплаты",
        choices=[
            (CustomerOrder.PaymentMethod.CASH, CustomerOrder.PaymentMethod.CASH.label),
            (CustomerOrder.PaymentMethod.CARD, CustomerOrder.PaymentMethod.CARD.label),
            (CustomerOrder.PaymentMethod.SBP, CustomerOrder.PaymentMethod.SBP.label),
        ],
        widget=forms.Select(attrs={"class": FIELD_CLASS}),
    )
    amount = forms.DecimalField(
        required=False,
        min_value=0.01,
        decimal_places=2,
        max_digits=10,
        label="Сумма",
        widget=forms.NumberInput(
            attrs={
                "class": FIELD_CLASS,
                "min": "0.01",
                "step": "0.01",
                "placeholder": "Если пусто, спишется весь остаток",
            }
        ),
    )
    outcome = forms.ChoiceField(
        label="Результат",
        choices=Outcome.choices,
        initial=Outcome.CAPTURED,
        widget=forms.Select(attrs={"class": FIELD_CLASS}),
    )
    external_reference = forms.CharField(
        required=False,
        max_length=64,
        label="Ссылка/чек",
        widget=forms.TextInput(
            attrs={
                "placeholder": "Например, slip-2048 или sbp-qr-77",
                "class": FIELD_CLASS,
            }
        ),
    )
    note = forms.CharField(
        required=False,
        label="Комментарий",
        widget=forms.TextInput(
            attrs={
                "placeholder": "Например, повторная попытка после отказа банка",
                "class": FIELD_CLASS,
            }
        ),
    )


class BackofficeOrderRefundForm(forms.Form):
    external_reference = forms.CharField(
        required=False,
        max_length=64,
        label="Ссылка/чек возврата",
        widget=forms.TextInput(
            attrs={
                "placeholder": "Например, refund-slip-2048",
                "class": FIELD_CLASS,
            }
        ),
    )
    note = forms.CharField(
        required=False,
        label="Комментарий",
        widget=forms.TextInput(
            attrs={
                "placeholder": "Например, возврат по просьбе гостя",
                "class": FIELD_CLASS,
            }
        ),
    )


class BackofficeOrderItemCancelForm(forms.Form):
    quantity = forms.IntegerField(
        min_value=1,
        label="Сколько отменить",
        widget=forms.NumberInput(
            attrs={
                "class": FIELD_CLASS,
                "min": "1",
            }
        ),
    )
    note = forms.CharField(
        required=False,
        label="Комментарий",
        widget=forms.TextInput(
            attrs={
                "placeholder": "Например, гость убрал одну позицию до кухни",
                "class": FIELD_CLASS,
            }
        ),
    )


class BackofficeOrderItemRefundForm(forms.Form):
    quantity = forms.IntegerField(
        min_value=1,
        label="Сколько вернуть",
        widget=forms.NumberInput(
            attrs={
                "class": FIELD_CLASS,
                "min": "1",
            }
        ),
    )
    external_reference = forms.CharField(
        required=False,
        max_length=64,
        label="Чек возврата",
        widget=forms.TextInput(
            attrs={
                "placeholder": "Например, refund-slip-2048",
                "class": FIELD_CLASS,
            }
        ),
    )
    note = forms.CharField(
        required=False,
        label="Комментарий",
        widget=forms.TextInput(
            attrs={
                "placeholder": "Например, вернули одну позицию по претензии гостя",
                "class": FIELD_CLASS,
            }
        ),
    )
