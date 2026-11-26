from django import forms

from apps.inventory.forms import FIELD_CLASS, TEXTAREA_CLASS
from apps.inventory.models import Ingredient
from apps.menu.models import MenuCategory, MenuItem, RecipeItem

CHECKBOX_CLASS = "h-4 w-4 rounded border-stone-300 text-brand-500 focus:ring-brand-500"


class MenuCategoryForm(forms.ModelForm):
    class Meta:
        model = MenuCategory
        fields = ("name", "description", "sort_order", "is_active")
        widgets = {
            "name": forms.TextInput(
                attrs={"class": FIELD_CLASS, "placeholder": "Например, Смузи"}
            ),
            "description": forms.Textarea(
                attrs={
                    "class": TEXTAREA_CLASS,
                    "rows": 3,
                    "placeholder": "Краткое описание категории для витрины и backoffice",
                }
            ),
            "sort_order": forms.NumberInput(
                attrs={"class": FIELD_CLASS, "step": "1", "min": "0"}
            ),
            "is_active": forms.CheckboxInput(attrs={"class": CHECKBOX_CLASS}),
        }
        labels = {
            "name": "Название",
            "description": "Описание",
            "sort_order": "Порядок",
            "is_active": "Категория активна",
        }


class MenuItemForm(forms.ModelForm):
    class Meta:
        model = MenuItem
        fields = (
            "category",
            "name",
            "description",
            "price",
            "output_weight",
            "preparation_time_minutes",
            "sort_order",
            "manual_stop_list",
            "is_featured",
            "is_published",
        )
        widgets = {
            "category": forms.Select(attrs={"class": FIELD_CLASS}),
            "name": forms.TextInput(
                attrs={"class": FIELD_CLASS, "placeholder": "Например, Berry Protein Shake"}
            ),
            "description": forms.Textarea(
                attrs={
                    "class": TEXTAREA_CLASS,
                    "rows": 3,
                    "placeholder": "Краткое описание позиции для гостя и персонала",
                }
            ),
            "price": forms.NumberInput(
                attrs={"class": FIELD_CLASS, "step": "0.01", "min": "0"}
            ),
            "output_weight": forms.NumberInput(
                attrs={"class": FIELD_CLASS, "step": "0.01", "min": "0"}
            ),
            "preparation_time_minutes": forms.NumberInput(
                attrs={"class": FIELD_CLASS, "step": "1", "min": "1"}
            ),
            "sort_order": forms.NumberInput(
                attrs={"class": FIELD_CLASS, "step": "1", "min": "0"}
            ),
            "manual_stop_list": forms.CheckboxInput(attrs={"class": CHECKBOX_CLASS}),
            "is_featured": forms.CheckboxInput(attrs={"class": CHECKBOX_CLASS}),
            "is_published": forms.CheckboxInput(attrs={"class": CHECKBOX_CLASS}),
        }
        labels = {
            "category": "Категория",
            "name": "Название позиции",
            "description": "Описание",
            "price": "Цена",
            "output_weight": "Выход порции",
            "preparation_time_minutes": "Время приготовления, мин",
            "sort_order": "Порядок",
            "manual_stop_list": "Ручной стоп-лист",
            "is_featured": "Показывать на витрине",
            "is_published": "Опубликована",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"].queryset = MenuCategory.objects.order_by("sort_order", "name")


class RecipeItemForm(forms.ModelForm):
    class Meta:
        model = RecipeItem
        fields = ("menu_item", "ingredient", "quantity")
        widgets = {
            "menu_item": forms.Select(attrs={"class": FIELD_CLASS}),
            "ingredient": forms.Select(attrs={"class": FIELD_CLASS}),
            "quantity": forms.NumberInput(
                attrs={"class": FIELD_CLASS, "step": "0.01", "min": "0.01"}
            ),
        }
        labels = {
            "menu_item": "Позиция меню",
            "ingredient": "Ингредиент",
            "quantity": "Количество на порцию",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["menu_item"].queryset = MenuItem.objects.select_related("category").order_by(
            "category__sort_order",
            "category__name",
            "sort_order",
            "name",
        )
        self.fields["ingredient"].queryset = Ingredient.objects.order_by("name")
