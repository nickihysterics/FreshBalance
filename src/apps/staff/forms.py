from django import forms
from django.contrib.auth.forms import AuthenticationForm

FIELD_CLASS = "field"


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
