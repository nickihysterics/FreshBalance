from datetime import timedelta
from decimal import Decimal

from django import forms
from django.utils import timezone

from apps.inventory.models import Ingredient, StockBatch, StockMovement, StocktakeLine, Supplier

FIELD_CLASS = (
    "w-full rounded-2xl border border-stone-300/70 bg-white px-4 py-3 text-sm text-ink-900 "
    "shadow-sm outline-none transition focus:border-brand-500"
)
TEXTAREA_CLASS = (
    "w-full rounded-2xl border border-stone-300/70 bg-white px-4 py-3 text-sm text-ink-900 "
    "shadow-sm outline-none transition focus:border-brand-500"
)


class StockReceiptForm(forms.ModelForm):
    class Meta:
        model = StockBatch
        fields = ("ingredient", "batch_code", "supplier", "quantity_received", "expires_at", "notes")
        widgets = {
            "ingredient": forms.Select(attrs={"class": FIELD_CLASS}),
            "batch_code": forms.TextInput(
                attrs={"class": FIELD_CLASS, "placeholder": "Например, YOG-2026-04-19"}
            ),
            "supplier": forms.TextInput(
                attrs={"class": FIELD_CLASS, "placeholder": "Название поставщика"}
            ),
            "quantity_received": forms.NumberInput(
                attrs={"class": FIELD_CLASS, "step": "0.01", "min": "0.01"}
            ),
            "expires_at": forms.DateInput(attrs={"class": FIELD_CLASS, "type": "date"}),
            "notes": forms.Textarea(
                attrs={
                    "class": TEXTAREA_CLASS,
                    "rows": 3,
                    "placeholder": "Комментарий к партии или условия хранения",
                }
            ),
        }
        labels = {
            "ingredient": "Ингредиент",
            "batch_code": "Код партии",
            "supplier": "Поставщик",
            "quantity_received": "Количество прихода",
            "expires_at": "Годен до",
            "notes": "Комментарий",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["ingredient"].queryset = Ingredient.objects.filter(is_active=True).order_by("name")
        self.fields["expires_at"].initial = timezone.localdate() + timedelta(days=3)

    def save(self, commit=True):
        instance = super().save(commit=False)
        instance.quantity_remaining = instance.quantity_received
        if commit:
            instance.save()
        return instance


class IngredientCatalogForm(forms.ModelForm):
    class Meta:
        model = Ingredient
        fields = (
            "name",
            "unit",
            "preferred_supplier",
            "calories_per_100_units",
            "proteins_per_100_units",
            "fats_per_100_units",
            "carbs_per_100_units",
            "min_stock_level",
            "shelf_life_days",
            "is_active",
            "notes",
        )
        widgets = {
            "name": forms.TextInput(
                attrs={"class": FIELD_CLASS, "placeholder": "Например, Кокосовое молоко"}
            ),
            "unit": forms.Select(attrs={"class": FIELD_CLASS}),
            "preferred_supplier": forms.Select(attrs={"class": FIELD_CLASS}),
            "calories_per_100_units": forms.NumberInput(
                attrs={"class": FIELD_CLASS, "step": "0.01", "min": "0"}
            ),
            "proteins_per_100_units": forms.NumberInput(
                attrs={"class": FIELD_CLASS, "step": "0.01", "min": "0"}
            ),
            "fats_per_100_units": forms.NumberInput(
                attrs={"class": FIELD_CLASS, "step": "0.01", "min": "0"}
            ),
            "carbs_per_100_units": forms.NumberInput(
                attrs={"class": FIELD_CLASS, "step": "0.01", "min": "0"}
            ),
            "min_stock_level": forms.NumberInput(
                attrs={"class": FIELD_CLASS, "step": "0.01", "min": "0"}
            ),
            "shelf_life_days": forms.NumberInput(
                attrs={"class": FIELD_CLASS, "step": "1", "min": "1"}
            ),
            "is_active": forms.CheckboxInput(
                attrs={
                    "class": "h-4 w-4 rounded border-stone-300 text-brand-500 focus:ring-brand-500",
                }
            ),
            "notes": forms.Textarea(
                attrs={
                    "class": TEXTAREA_CLASS,
                    "rows": 3,
                    "placeholder": "Например, хранить отдельно и использовать только в холодных напитках",
                }
            ),
        }
        labels = {
            "name": "Название",
            "unit": "Единица учета",
            "preferred_supplier": "Основной поставщик",
            "calories_per_100_units": "Ккал на 100 единиц",
            "proteins_per_100_units": "Белки",
            "fats_per_100_units": "Жиры",
            "carbs_per_100_units": "Углеводы",
            "min_stock_level": "Минимальный остаток",
            "shelf_life_days": "Срок хранения, дней",
            "is_active": "Активен",
            "notes": "Комментарий",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["preferred_supplier"].queryset = Supplier.objects.order_by("name")
        self.fields["preferred_supplier"].required = False


class StockWriteOffForm(forms.Form):
    ingredient = forms.ModelChoiceField(
        queryset=Ingredient.objects.none(),
        label="Ингредиент",
        widget=forms.Select(attrs={"class": FIELD_CLASS}),
    )
    quantity = forms.DecimalField(
        max_digits=10,
        decimal_places=2,
        min_value=0.01,
        label="Количество",
        widget=forms.NumberInput(attrs={"class": FIELD_CLASS, "step": "0.01", "min": "0.01"}),
    )
    reason = forms.ChoiceField(
        label="Причина списания",
        choices=[
            (StockMovement.MovementType.SPOILAGE, StockMovement.MovementType.SPOILAGE.label),
            (StockMovement.MovementType.EXPIRY, StockMovement.MovementType.EXPIRY.label),
            (StockMovement.MovementType.ADJUSTMENT, StockMovement.MovementType.ADJUSTMENT.label),
        ],
        widget=forms.Select(attrs={"class": FIELD_CLASS}),
    )
    note = forms.CharField(
        required=False,
        label="Комментарий",
        widget=forms.Textarea(
            attrs={
                "class": TEXTAREA_CLASS,
                "rows": 3,
                "placeholder": "Например, повреждение упаковки или инвентаризационная корректировка",
            }
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["ingredient"].queryset = Ingredient.objects.filter(is_active=True).order_by("name")


class SupplierForm(forms.ModelForm):
    class Meta:
        model = Supplier
        fields = ("name", "contact_name", "phone", "email", "lead_time_days", "notes")
        widgets = {
            "name": forms.TextInput(
                attrs={"class": FIELD_CLASS, "placeholder": "Например, GreenFarm Logistics"}
            ),
            "contact_name": forms.TextInput(
                attrs={"class": FIELD_CLASS, "placeholder": "Контакт со стороны поставщика"}
            ),
            "phone": forms.TextInput(
                attrs={"class": FIELD_CLASS, "placeholder": "+7 999 123-45-67"}
            ),
            "email": forms.EmailInput(
                attrs={"class": FIELD_CLASS, "placeholder": "supply@example.com"}
            ),
            "lead_time_days": forms.NumberInput(
                attrs={"class": FIELD_CLASS, "min": "1", "step": "1"}
            ),
            "notes": forms.Textarea(
                attrs={
                    "class": TEXTAREA_CLASS,
                    "rows": 3,
                    "placeholder": "Условия поставки, график, особенности упаковки",
                }
            ),
        }
        labels = {
            "name": "Название",
            "contact_name": "Контактное лицо",
            "phone": "Телефон",
            "email": "Email",
            "lead_time_days": "Срок поставки, дней",
            "notes": "Комментарий",
        }


class PurchaseOrderForm(forms.Form):
    supplier = forms.ModelChoiceField(
        queryset=Supplier.objects.none(),
        label="Поставщик",
        widget=forms.Select(attrs={"class": FIELD_CLASS}),
    )
    expected_for = forms.DateField(
        required=False,
        label="Ожидаемая поставка",
        widget=forms.DateInput(attrs={"class": FIELD_CLASS, "type": "date"}),
    )
    comment = forms.CharField(
        required=False,
        label="Комментарий",
        widget=forms.Textarea(
            attrs={
                "class": TEXTAREA_CLASS,
                "rows": 3,
                "placeholder": "Например, утренняя поставка до 10:00",
            }
        ),
    )

    def __init__(self, *args, ingredients=None, selected_supplier=None, **kwargs):
        self.ingredients = list(
            ingredients or Ingredient.objects.filter(is_active=True).prefetch_related("batches").order_by("name")
        )
        self.selected_supplier = selected_supplier
        super().__init__(*args, **kwargs)
        self.fields["supplier"].queryset = Supplier.objects.filter(is_active=True).order_by("name")
        self.fields["expected_for"].initial = timezone.localdate() + timedelta(days=1)
        if self.selected_supplier is not None:
            self.fields["supplier"].initial = self.selected_supplier

        for ingredient in self.ingredients:
            recommended_quantity = self._recommended_quantity(ingredient)
            self.fields[self._field_name(ingredient)] = forms.DecimalField(
                required=False,
                max_digits=10,
                decimal_places=2,
                min_value=0,
                label=ingredient.name,
                initial=recommended_quantity if recommended_quantity > Decimal("0.00") else None,
                widget=forms.NumberInput(
                    attrs={
                        "class": FIELD_CLASS,
                        "step": "0.01",
                        "min": "0",
                    }
                ),
            )

    @staticmethod
    def _recommended_quantity(ingredient):
        shortage = ingredient.min_stock_level - ingredient.available_quantity
        return max(shortage, Decimal("0.00")).quantize(Decimal("0.01"))

    @staticmethod
    def _field_name(ingredient):
        return f"ingredient_{ingredient.pk}"

    def clean(self):
        cleaned_data = super().clean()
        if any(quantity for _, quantity in self.get_selected_items(cleaned_data)):
            return cleaned_data

        raise forms.ValidationError("Укажите количество хотя бы для одного ингредиента.")

    def get_selected_items(self, cleaned_data=None):
        cleaned_data = cleaned_data or getattr(self, "cleaned_data", {})
        selected_items = []
        for ingredient in self.ingredients:
            quantity = cleaned_data.get(self._field_name(ingredient))
            if not quantity:
                continue
            selected_items.append((ingredient, quantity))
        return selected_items

    def get_ingredient_rows(self):
        rows = []
        for ingredient in self.ingredients:
            field_name = self._field_name(ingredient)
            rows.append(
                {
                    "ingredient": ingredient,
                    "field": self[field_name],
                    "recommended_quantity": self._recommended_quantity(ingredient),
                    "is_low_stock": ingredient.is_below_min_stock,
                    "preferred_supplier": ingredient.preferred_supplier,
                }
            )
        return rows


class StocktakeForm(forms.Form):
    is_shift_close = forms.BooleanField(
        required=False,
        initial=True,
        label="Закрытие смены",
        widget=forms.CheckboxInput(
            attrs={
                "class": "h-4 w-4 rounded border-stone-300 text-brand-500 focus:ring-brand-500",
            }
        ),
    )
    comment = forms.CharField(
        required=False,
        label="Комментарий к пересчету",
        widget=forms.Textarea(
            attrs={
                "class": TEXTAREA_CLASS,
                "rows": 3,
                "placeholder": "Например, вечерний пересчет смены после закрытия кухни",
            }
        ),
    )

    def __init__(self, *args, ingredients=None, **kwargs):
        self.ingredients = list(
            ingredients or Ingredient.objects.filter(is_active=True).prefetch_related("batches").order_by("name")
        )
        self.expected_quantities = {}
        super().__init__(*args, **kwargs)

        for ingredient in self.ingredients:
            expected_quantity = ingredient.available_quantity
            self.expected_quantities[ingredient.pk] = expected_quantity
            self.fields[self._field_name(ingredient)] = forms.DecimalField(
                max_digits=10,
                decimal_places=2,
                min_value=0,
                label=ingredient.name,
                initial=expected_quantity,
                widget=forms.NumberInput(
                    attrs={
                        "class": FIELD_CLASS,
                        "step": "0.01",
                        "min": "0",
                    }
                ),
            )
            self.fields[self._reason_field_name(ingredient)] = forms.ChoiceField(
                required=False,
                label=f"Причина расхождения: {ingredient.name}",
                choices=[
                    ("", "Выберите причину"),
                    *[
                        (reason.value, reason.label)
                        for reason in StocktakeLine.DiscrepancyReason
                        if reason != StocktakeLine.DiscrepancyReason.MATCH
                    ],
                ],
                widget=forms.Select(attrs={"class": FIELD_CLASS}),
            )
            self.fields[self._note_field_name(ingredient)] = forms.CharField(
                required=False,
                label=f"Комментарий: {ingredient.name}",
                widget=forms.TextInput(
                    attrs={
                        "class": FIELD_CLASS,
                        "placeholder": "Краткое пояснение по расхождению",
                    }
                ),
            )

    @staticmethod
    def _field_name(ingredient):
        return f"actual_{ingredient.pk}"

    @staticmethod
    def _reason_field_name(ingredient):
        return f"reason_{ingredient.pk}"

    @staticmethod
    def _note_field_name(ingredient):
        return f"note_{ingredient.pk}"

    def clean(self):
        cleaned_data = super().clean()
        for ingredient in self.ingredients:
            actual_quantity = cleaned_data.get(self._field_name(ingredient))
            if actual_quantity is None:
                continue

            expected_quantity = self.expected_quantities[ingredient.pk]
            difference_quantity = Decimal(str(actual_quantity)) - expected_quantity
            reason_field_name = self._reason_field_name(ingredient)
            selected_reason = cleaned_data.get(reason_field_name)

            if difference_quantity != Decimal("0.00") and not selected_reason:
                self.add_error(reason_field_name, "Укажите причину расхождения.")
            elif difference_quantity == Decimal("0.00"):
                cleaned_data[reason_field_name] = StocktakeLine.DiscrepancyReason.MATCH

        return cleaned_data

    def get_counted_items(self):
        counted_items = []
        for ingredient in self.ingredients:
            counted_items.append(
                {
                    "ingredient": ingredient,
                    "expected_quantity": self.expected_quantities[ingredient.pk],
                    "actual_quantity": self.cleaned_data[self._field_name(ingredient)],
                    "discrepancy_reason": self.cleaned_data[self._reason_field_name(ingredient)],
                    "note": self.cleaned_data[self._note_field_name(ingredient)],
                }
            )
        return counted_items

    def get_count_rows(self):
        rows = []
        bound_cleaned = self.cleaned_data if hasattr(self, "cleaned_data") else {}
        for ingredient in self.ingredients:
            field_name = self._field_name(ingredient)
            reason_field_name = self._reason_field_name(ingredient)
            note_field_name = self._note_field_name(ingredient)
            actual_quantity = bound_cleaned.get(field_name, self.fields[field_name].initial)
            expected_quantity = self.expected_quantities[ingredient.pk]
            difference_quantity = Decimal(str(actual_quantity)) - expected_quantity
            rows.append(
                {
                    "ingredient": ingredient,
                    "field": self[field_name],
                    "reason_field": self[reason_field_name],
                    "note_field": self[note_field_name],
                    "expected_quantity": expected_quantity,
                    "actual_quantity": actual_quantity,
                    "difference_quantity": difference_quantity.quantize(Decimal("0.01")),
                    "selected_reason": bound_cleaned.get(reason_field_name, self.fields[reason_field_name].initial),
                }
            )
        return rows
