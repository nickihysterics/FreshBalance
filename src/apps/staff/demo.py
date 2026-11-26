from apps.staff.models import EmployeeProfile

DEMO_PASSWORD = "freshbalance123"
DEMO_ACCOUNTS = [
    {
        "username": "director",
        "first_name": "Дарья",
        "last_name": "Директор",
        "role": EmployeeProfile.Role.DIRECTOR,
        "phone": "+7 900 100-00-01",
    },
    {
        "username": "operations",
        "first_name": "Олег",
        "last_name": "Управляющий",
        "role": EmployeeProfile.Role.OPERATIONS_MANAGER,
        "phone": "+7 900 100-00-02",
    },
    {
        "username": "manager",
        "first_name": "Марина",
        "last_name": "Менеджер",
        "role": EmployeeProfile.Role.MANAGER,
        "phone": "+7 900 100-00-03",
    },
    {
        "username": "barista",
        "first_name": "Борис",
        "last_name": "Бариста",
        "role": EmployeeProfile.Role.BARISTA,
        "phone": "+7 900 100-00-04",
    },
    {
        "username": "waiter",
        "first_name": "Виктор",
        "last_name": "Официант",
        "role": EmployeeProfile.Role.WAITER,
        "phone": "+7 900 100-00-05",
    },
]
