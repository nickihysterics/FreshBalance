from django import forms
from django.contrib.auth.forms import AuthenticationForm

FIELD_CLASS = (
    "w-full rounded-2xl border border-stone-300/70 bg-white px-4 py-3 text-sm text-ink-900 "
    "shadow-sm outline-none transition focus:border-brand-500"
)


class StaffAuthenticationForm(AuthenticationForm):
    username = forms.CharField(
        label="Логин",
        widget=forms.TextInput(
            attrs={
                "class": FIELD_CLASS,
                "placeholder": "director / waiter / barista",
                "autofocus": True,
            }
        ),
    )
    password = forms.CharField(
        label="Пароль",
        strip=False,
        widget=forms.PasswordInput(
            attrs={
                "class": FIELD_CLASS,
                "placeholder": "Введите пароль",
            }
        ),
    )
