# FreshBalance · архитектура

## Компоненты

```mermaid
flowchart LR
    Browser[Браузер] -->|HTTP| Web[Django]
    Web -->|ORM| DB[(PostgreSQL)]
    Web -->|Задания| Queue[(Redis)]
    Queue --> Worker[Celery]
    Worker --> DB
```

Код приложения находится в [src/apps](../src/apps/). Django выбирает представление по [маршруту](reference.md), проверяет доступ и формирует HTML или ответ API. Стили и сценарии лежат в [assets](../assets/). Браузер загружает их напрямую. Отдельная сборка интерфейса не требуется.

## Меню и корзина

```mermaid
sequenceDiagram
    actor U as Гость
    participant W as Django
    participant D as PostgreSQL
    U->>W: Открыть раздел
    alt Доступ разрешён
        W->>D: Выбрать доступные записи
        D-->>W: Данные
        W-->>U: Страница или пустой список
    else Требуется авторизация
        W-->>U: Вход или отказ в доступе
    end
```

## Основные связи

```mermaid
erDiagram
    MenuCategory ||--o{ MenuItem : groups
    MenuItem ||--o{ CustomerOrderItem : identifies
    CustomerOrder ||--o{ CustomerOrderItem : contains
    CustomerOrder ||--o{ OrderPayment : records
```

Структура полей и внешних ключей приведена в [справочнике ORM](reference.md#модель-данных). При изменении модели проверьте миграции, форму ввода и вывод связанных объектов.
