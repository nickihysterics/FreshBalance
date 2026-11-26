from django.contrib import admin

from apps.menu.models import MenuCategory, MenuItem, RecipeItem
from apps.staff.admin_mixins import ManagementAdminMixin


class RecipeItemInline(admin.TabularInline):
    model = RecipeItem
    extra = 1
    autocomplete_fields = ("ingredient",)


@admin.register(MenuCategory)
class MenuCategoryAdmin(ManagementAdminMixin, admin.ModelAdmin):
    list_display = ("name", "sort_order", "is_active")
    list_editable = ("sort_order", "is_active")
    search_fields = ("name",)


@admin.register(MenuItem)
class MenuItemAdmin(ManagementAdminMixin, admin.ModelAdmin):
    list_display = (
        "name",
        "category",
        "price",
        "calories_display",
        "available_portions",
        "is_on_stop_list_display",
        "is_published",
    )
    list_filter = ("category", "is_published", "manual_stop_list", "is_featured")
    list_select_related = ("category",)
    search_fields = ("name", "description")
    inlines = [RecipeItemInline]

    @admin.display(description="Ккал")
    def calories_display(self, obj):
        return obj.calories

    @admin.display(boolean=True, description="Стоп-лист")
    def is_on_stop_list_display(self, obj):
        return obj.is_on_stop_list


@admin.register(RecipeItem)
class RecipeItemAdmin(ManagementAdminMixin, admin.ModelAdmin):
    list_display = ("menu_item", "ingredient", "quantity", "unit")
    list_select_related = ("menu_item", "ingredient")
    search_fields = ("menu_item__name", "ingredient__name")
