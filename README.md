# MAX Mirror Bot — backend (MVP)

FastAPI-бэкенд для бота в мессенджере MAX. Сценарий MVP:

1. Пользователь открывает MAX-бота → бот присылает приветствие с кнопкой «Синхронизировать канал».
2. По нажатию кнопки бот объясняет: нужно создать MAX-канал и добавить бота администратором.
3. Когда MAX присылает webhook `update_type=bot_added` с `is_channel=true`, backend сохраняет `chat_id` канала в базу и пишет пользователю: «Канал MAX подключён. Теперь отправьте ссылку на Telegram-канал».
4. Backend умеет отправить тестовый пост в подключённый канал через MAX API `POST /messages`.

## Стек

Python 3.12 · FastAPI · SQLAlchemy 2 (async, asyncpg) · Alembic · PostgreSQL · httpx · pydantic-settings · Docker Compose

## Запуск

```bash
cp .env.example .env
# впишите MAX_BOT_TOKEN (платформа MAX: Чат-боты → Расширенные настройки)
docker compose up --build
```

Миграции Alembic применяются автоматически при старте контейнера `app`.

## Регистрация webhook в MAX

MAX доставляет события только на HTTPS-endpoint. Опубликуйте `https://<ваш-домен>/webhooks/max` и подпишитесь:

```bash
curl -X POST "https://platform-api.max.ru/subscriptions" \
  -H "Authorization: <MAX_BOT_TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{
    "url": "https://your-domain.com/webhooks/max",
    "update_types": ["bot_started", "bot_added", "message_callback"],
    "secret": "<MAX_WEBHOOK_SECRET>"
  }'
```

Если указали `secret`, продублируйте его в `.env` (`MAX_WEBHOOK_SECRET`) — backend будет проверять заголовок `X-Max-Bot-Api-Secret`.

## API

| Метод | Путь | Описание |
| --- | --- | --- |
| `POST` | `/webhooks/max` | Webhook для событий MAX (`bot_started`, `bot_added`, `message_callback`) |
| `GET` | `/channels` | Список подключённых MAX-каналов |
| `POST` | `/channels/{connection_id}/test-post` | Отправить тестовый пост в подключённый канал |
| `GET` | `/health` | Health check |

Пример тестового поста:

```bash
curl -X POST http://localhost:8000/channels/1/test-post \
  -H "Content-Type: application/json" \
  -d '{"text": "Тестовый пост из MAX Mirror Bot"}'
```

## Переменные окружения

| Переменная | Описание |
| --- | --- |
| `DATABASE_URL` | `postgresql+asyncpg://user:pass@host:5432/db` |
| `MAX_BOT_TOKEN` | Токен бота MAX (обязательно) |
| `MAX_API_BASE_URL` | База MAX Bot API, по умолчанию `https://platform-api.max.ru` |
| `MAX_WEBHOOK_SECRET` | Секрет для проверки `X-Max-Bot-Api-Secret` (опционально) |

## Структура

```
app/
├── main.py              # FastAPI app, lifespan, роутеры
├── config.py            # Settings (pydantic-settings)
├── db.py                # async engine, sessionmaker, Base
├── models.py            # User, MaxChannelConnection, SyncProject, PostMapping
├── max_client.py        # httpx-клиент MAX Bot API
├── schemas.py           # Pydantic-схемы Update от MAX
├── routes/
│   ├── max_webhook.py   # POST /webhooks/max
│   └── channels.py      # GET /channels, POST /channels/{id}/test-post
└── services/
    └── onboarding.py    # логика bot_started / bot_added / callback
```
