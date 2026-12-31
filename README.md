# Hookstream

[![CI](https://github.com/ilakazurov218-source/webhook.project/actions/workflows/ci.yml/badge.svg)](https://github.com/ilakazurov218-source/webhook.project/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)

Платформа доставки исходящих вебхуков (в духе Svix / Stripe Webhooks): клиенты публикуют события, платформа асинхронно доставляет их на зарегистрированные HTTP-эндпоинты с HMAC-подписью, ретраями, историей попыток, replay и автоматическим отключением «упавших» получателей.

Стек: **FastAPI + ARQ (Redis) + httpx + SQLAlchemy 2.0 (async) + PostgreSQL + Alembic + Docker**.

## Возможности

- **Multi-tenant**: тенанты и API-ключи (`whk_...`), в БД хранится только SHA-256 хэш ключа; ключи создаются через CLI.
- **Эндпоинты**: CRUD, фильтр по типам событий с wildcard-паттернами (`invoice.*`, `*`, `order.created`), включение/выключение, ротация подписывающего секрета (`whsec_...`, шифруется в БД через Fernet, ключ выводится из `APP_SECRET`), тестовый `ping`.
- **События**: публикация с fan-out по всем подходящим эндпоинтам или адресно (`endpoint_ids`), идемпотентность через `idempotency_key` в теле или заголовок `Idempotency-Key` (повтор возвращает `200` с тем же событием), лимит размера `data`.
- **Доставка**: фоновая через ARQ-воркер, HMAC-SHA256 подпись (`X-Webhook-Signature: v1,<hex>`), экспоненциальный бэкофф с jitter, `Retry-After`-независимый `next_attempt_at`, Redis-локи от двойной отправки, полная история попыток (код ответа, тело ответа до 2 КБ, ошибка, длительность).
- **Надёжность**: sweeper (cron каждые 30 с) переотправляет «зависшие»/потерянные доставки и переводит в `failed` доставки для отключённых эндпоинтов; авто-отключение эндпоинта после `ENDPOINT_FAILURE_THRESHOLD` подряд неудачных попыток.
- **Replay** завершённой доставки — создаёт новую доставку для того же события и эндпоинта.
- **Безопасность**: SSRF-защита (блокировка loopback/private/link-local/metadata адресов) с **DNS-pinning** — соединение идёт на проверенный IP, а `Host`/SNI сохраняют исходное имя (защита от DNS rebinding); security-заголовки (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`, CSP `frame-ancestors 'none'`, HSTS в production); лимит размера тела запроса `MAX_REQUEST_BODY_BYTES` (`413`); Swagger/ReDoc/OpenAPI отключены в production по умолчанию (`EXPOSE_DOCS=true` включает); rate limit на API-ключ через Redis (fail-open), защита секретов в prod, constant-time сравнение подписей и ключей; в `docker compose` Redis с паролем, порты опубликованы только на `127.0.0.1`.
- **Наблюдаемость**: JSON-логи, `X-Request-ID` в каждом ответе, `/healthz` и `/readyz` (проверка БД и Redis).
- **Деплой**: `docker-compose.yml` с PostgreSQL, Redis, API, воркером и демо-приёмником; `render.yaml` Blueprint для бесплатного деплоя с встроенным воркером (`EMBEDDED_WORKER=true`).

## Архитектура

```
               +-------------------+
  client ----> |  FastAPI API      |----> PostgreSQL (tenants, api_keys, endpoints,
  (whsec api)  |  /v1/*            |                  events, deliveries, delivery_attempts)
               +---------+---------+
                         | enqueue_job (ARQ)
                         v
                   +-----------+         +------------------+
                   |   Redis   | <-----> |  ARQ worker      | ---- HTTP POST ----> webhook receiver
                   | queue +   |         |  deliver_webhook |   (HMAC signed, retries,
                   | locks +   |         |  sweep (cron)    |    attempts recorded)
                   | rate limit|         +------------------+
                   +-----------+
```

- API коммитит событие и доставки в БД, затем ставит задачи `deliver_webhook` в ARQ (ошибки enqueue не теряют доставку — её подхватит sweeper).
- Воркер забирает доставку под локом `lock:delivery:<id>`, отправляет HTTP-запрос вне транзакции БД, затем в отдельной транзакции записывает попытку и новый статус.
- При неудаче: `retrying` + `next_attempt_at` + отложенная задача ARQ (`_defer_by`); после исчерпания попыток — `failed`.
- Cron-задача `sweep_deliveries` раз в 30 секунд возвращает в очередь «созревшие» доставки (страховка от потерянных задач Redis и падений воркера).
- `EMBEDDED_WORKER=true` запускает ARQ-воркер внутри процесса API (для бесплатных single-service деплоев на Render); в production лучше отдельный сервис-воркер.

## Быстрый старт (Docker Compose)

### Установка Docker (Windows)

Docker нужен только для запуска полного стека (PostgreSQL + Redis + API + воркер + приёмник). Для запуска тестов достаточно Python — см. раздел «Тесты и линтер».

1. Скачайте **Docker Desktop for Windows**: https://www.docker.com/products/docker-desktop/
   (или установите из терминала: `winget install -e --id Docker.DockerDesktop`).
2. Установщик использует бэкенд **WSL 2** (если WSL ещё не установлен, выполните `wsl --install` в PowerShell от администратора и перезагрузитесь).
3. Запустите Docker Desktop и дождитесь статуса **Engine running**. Проверка в терминале: `docker version` и `docker compose version`.
4. Linux/macOS: Docker Desktop или Docker Engine + плагин `docker compose` (на Linux также можно поставить только `docker.io` и `docker-compose-plugin`).

### Запуск

```bash
docker compose up --build -d
docker compose ps
```

Поднимутся: `db` (PostgreSQL 16), `redis`, `api` (http://localhost:8000, миграции применяются при старте), `worker` и `receiver` (демо-приёмник на http://localhost:9000). В dev-окружении документация API доступна на http://localhost:8000/docs, спецификация: http://localhost:8000/openapi.json (в production выключены, пока не задано `EXPOSE_DOCS=true`).

Redis в compose защищён паролем `REDIS_PASSWORD` (по умолчанию `local-dev-redis-pass`, переопределяется в `.env`); порты всех сервисов привязаны к `127.0.0.1`.

Создайте тенанта и получите API-ключ:

```bash
docker compose exec api python -m app.cli create-tenant "Demo"
# Tenant created: Demo (<tenant_id>)
# API key (store it now, it will not be shown again):
# whk_...
```

Демо-сценарий (PowerShell / bash аналогично, ниже — bash):

```bash
export KEY="whk_...подставьте_ключ..."

# 1. Эндпоинт, который первые 2 попытки отвечает 500, затем 200
curl -s -X POST http://localhost:8000/v1/endpoints \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"name":"demo-receiver","url":"http://receiver:9000/hook?fail=2","event_types":["invoice.*"]}'
# В ответе придет "secret": "whsec_..." (показывается только при создании/ротации)

# 2. Публикуем событие
curl -s -X POST http://localhost:8000/v1/events \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -H "Idempotency-Key: order-42" \
  -d '{"type":"invoice.paid","data":{"amount":4200,"currency":"usd"}}'
# 201 + {"id": "<event_id>", "delivery_ids": ["<delivery_id>"], ...}
# Повтор с тем же Idempotency-Key вернёт 200 и то же событие

# 3. Смотрим доставку и историю попыток
curl -s http://localhost:8000/v1/deliveries/<delivery_id> -H "Authorization: Bearer $KEY"
```

В логах приёмника (`docker compose logs -f receiver`) увидите три попытки: `simulated failure 1/2 -> 500`, `simulated failure 2/2 -> 500`, `accepted -> 200`. Чтобы приёмник проверял подпись, перезапустите его с секретом эндпоинта:

```bash
DEMO_WEBHOOK_SECRET=whsec_... docker compose up -d receiver
```

Сквозной smoke-тест против запущенного стека:

```bash
python scripts/smoke_test.py --api-url http://localhost:8000 \
  --api-key "$KEY" --endpoint-url "http://receiver:9000/hook?fail=1"
```

## Анатомия доставки

Запрос: `POST` на URL эндпоинта с телом — каноническим JSON (ключи отсортированы, без пробелов, UTF-8):

```json
{"created_at":"2026-01-01T12:00:00+00:00","data":{"amount":4200,"currency":"usd"},"id":"<event_id>","type":"invoice.paid"}
```

Заголовки:

| Заголовок | Значение |
| --- | --- |
| `Content-Type` | `application/json` |
| `User-Agent` | `Hookstream-Webhooks/1.0` (`WEBHOOK_USER_AGENT`) |
| `X-Webhook-Id` | ID события |
| `X-Webhook-Delivery` | ID доставки (уникален; при replay — новый) |
| `X-Webhook-Attempt` | Номер попытки, начиная с 1 |
| `X-Webhook-Timestamp` | Unix-время отправки (секунды) |
| `X-Webhook-Signature` | `v1,<hex HMAC-SHA256>` под сообщением `f"{timestamp}." + body` с ключом-секретом эндпоинта (допустимо несколько подписей через пробел) |

Успех — любой ответ `2xx`. Редиректы не выполняются (`follow_redirects=False`, `3xx` считается ошибкой).

Проверка подписи на стороне получателя (Python):

```python
from app.core.security import verify_signature

ok = verify_signature(
    secret="whsec_...",                                  # секрет эндпоинта
    timestamp=int(request.headers["X-Webhook-Timestamp"]),
    body=await request.body(),                           # сырые байты тела
    signature_header=request.headers["X-Webhook-Signature"],
    tolerance_seconds=300,                               # окно против replay
)
```

Вручную: `hmac_sha256(secret, f"{timestamp}.".encode() + body).hexdigest()` и сравнить с частью после `v1,` за постоянное время. Секрет ротируется через `POST /v1/endpoints/{id}/rotate-secret`, старый перестаёт работать сразу.

## Ретраи и авто-отключение

- Статусы доставки: `pending` → `retrying` → `succeeded` | `failed`.
- После неудачной попытки `k` (если `k < max_attempts`) задержка до следующей:
  `min(max_seconds, base * factor^(k-1)) * (1 - jitter * rng)`, где `rng ∈ [0,1]`.
  По умолчанию: `base=10s`, `factor=2`, `max=3600s`, `jitter=0.25`, `max_attempts=6`:

  | Провалившаяся попытка | Задержка (без jitter) | С jitter (0.25) |
  | --- | --- | --- |
  | 1 | 10 с | 7.5–10 с |
  | 2 | 20 с | 15–20 с |
  | 3 | 40 с | 30–40 с |
  | 4 | 80 с | 60–80 с |
  | 5 | 160 с | 120–160 с |
  | 6 | доставка становится `failed` | |

- Каждая попытка сохраняется в `delivery_attempts` (номер, HTTP-статус, обрезанное тело ответа, ошибка сети/таймаута/SSRF, длительность).
- Успешная доставка сбрасывает `consecutive_failures` эндпоинта в 0; каждая неудачная попытка увеличивает счётчик. При достижении `ENDPOINT_FAILURE_THRESHOLD` (по умолчанию 20) эндпоинт отключается (`disabled_reason="auto_disabled_after_failures"`), а все его активные доставки переводятся в `failed` (`last_error="endpoint_disabled"`). После включения эндпоинта счётчик обнуляется; «зависшие» доставки отключённых эндпоинтов закрывает sweeper.
- Replay (`POST /v1/deliveries/{id}/replay`) разрешён только для завершённых доставок (`succeeded`/`failed`) и включённого эндпоинта; создаёт новую доставку с теми же событием и эндпоинтом.

## API

Все эндпоинты `/v1/*` требуют `Authorization: Bearer whk_...`. Ошибки в едином формате: `{"error": {"code": "...", "message": "...", "details": ...}}`. Списки пагинируются (`limit` 1..200, по умолчанию 50; `offset`) и возвращают `{"items": [...], "total": N, "limit": L, "offset": O}`.

| Метод и путь | Описание |
| --- | --- |
| `GET /healthz` | Liveness: статус, версия, окружение |
| `GET /readyz` | Readiness: пинг БД и Redis (`503`, если что-то недоступно) |
| `GET /v1/me` | Текущий тенант и информация об API-ключе |
| `POST /v1/endpoints` | Создать эндпоинт; в ответе `secret` (показывается один раз) |
| `GET /v1/endpoints` | Список эндпоинтов (`?enabled=true|false`) |
| `GET /v1/endpoints/{id}` | Эндпоинт (без секрета) |
| `PATCH /v1/endpoints/{id}` | Изменить `name`, `url`, `description`, `event_types`, `enabled`; повторное включение сбрасывает `consecutive_failures` |
| `DELETE /v1/endpoints/{id}` | Удалить эндпоинт вместе с его доставками (`204`) |
| `POST /v1/endpoints/{id}/rotate-secret` | Выпустить новый секрет подписи |
| `POST /v1/endpoints/{id}/ping` | Отправить тестовое событие `endpoint.ping` только этому эндпоинту |
| `POST /v1/events` | Опубликовать событие: `{type, data, idempotency_key?, endpoint_ids?}`; `201` — создано, `200` — идемпотентный повтор |
| `GET /v1/events` | Список событий (`?type=...`) |
| `GET /v1/events/{id}` | Событие со списком доставок |
| `GET /v1/deliveries` | Список доставок (`?status=&endpoint_id=&event_id=`) |
| `GET /v1/deliveries/{id}` | Доставка + попытки + краткие событие и эндпоинт |
| `POST /v1/deliveries/{id}/replay` | Повторить завершённую доставку (новая доставка, `201`) |

Коды ошибок: `400`/`422` (`validation_error`, `unknown_endpoints`, `inactive_endpoints`), `401` (`unauthorized`, `invalid_api_key`), `404` (`not_found`), `409` (`endpoint_disabled`, `delivery_in_progress`), `413` (`payload_too_large`), `429` (`rate_limited`, с `Retry-After`). Rate limit — фиксированное окно 60 с на API-ключ (`RATE_LIMIT_PER_MINUTE`, `0` отключает).

## Конфигурация

Переменные окружения (регистр не важен, `.env` читается автоматически; см. `.env.example`):

| Переменная | По умолчанию | Назначение |
| --- | --- | --- |
| `ENVIRONMENT` | `development` | `development` / `staging` / `production`; в production требуется сильный `APP_SECRET` |
| `LOG_LEVEL` | `INFO` | Уровень JSON-логов |
| `DATABASE_URL` | `postgresql+asyncpg://webhooks:webhooks@localhost:5432/webhooks` | URL БД; `postgres://` и `postgresql://` нормализуются в `postgresql+asyncpg://`, `sslmode=require` → `ssl=require` |
| `REDIS_URL` | `redis://localhost:6379/0` | Redis для ARQ, локов, rate limit (поддерживается `rediss://`) |
| `APP_SECRET` | `dev-secret-change-me` | Шифрование секретов эндпоинтов; менять нельзя без перевыпуска секретов; в prod — минимум 16 символов, не из списка слабых |
| `WEBHOOK_ALLOW_PRIVATE_URLS` | `false` | Разрешить доставку на приватные/loopback адреса (SSRF-защита); включается только локально/в compose |
| `WEBHOOK_MAX_ATTEMPTS` | `6` | Максимум попыток на доставку |
| `WEBHOOK_BACKOFF_BASE_SECONDS` | `10` | Базовая задержка ретрая |
| `WEBHOOK_BACKOFF_FACTOR` | `2` | Множитель (≥ 1.0) |
| `WEBHOOK_BACKOFF_MAX_SECONDS` | `3600` | Потолок задержки |
| `WEBHOOK_BACKOFF_JITTER` | `0.25` | Джиттер 0..1 (доля от задержки) |
| `WEBHOOK_TIMEOUT_CONNECT` / `WEBHOOK_TIMEOUT_READ` | `5` / `10` | Таймауты httpx, сек |
| `WEBHOOK_RESPONSE_BODY_LIMIT` | `2048` | Сколько байт ответа получателя сохранять |
| `WEBHOOK_PAYLOAD_MAX_BYTES` | `262144` | Максимальный размер `data` события (иначе `413`) |
| `WEBHOOK_SIGNATURE_TOLERANCE_SECONDS` | `300` | Окно проверки timestamp (справочно для получателей) |
| `WEBHOOK_USER_AGENT` | `Hookstream-Webhooks/1.0` | User-Agent исходящих запросов |
| `ENDPOINT_FAILURE_THRESHOLD` | `20` | Неудачных попыток подряд до авто-отключения эндпоинта |
| `DELIVERY_LOCK_TTL_SECONDS` | `90` | TTL лока доставки |
| `RATE_LIMIT_PER_MINUTE` | `120` | Лимит запросов на API-ключ в минуту (`0` — выкл.) |
| `MAX_REQUEST_BODY_BYTES` | `1048576` | Максимальный размер тела HTTP-запроса в байтах (иначе `413`; `0` — выкл.) |
| `EXPOSE_DOCS` | `false` | Показывать `/docs`, `/redoc`, `/openapi.json` в production (в dev/staging всегда включены) |
| `QUEUE_NAME` | `arq:queue` | Имя очереди ARQ |
| `WORKER_MAX_JOBS` / `WORKER_JOB_TIMEOUT` | `50` / `60` | Параллелизм и таймаут задач воркера |
| `SWEEPER_BATCH_SIZE` / `SWEEPER_LOCK_TTL_SECONDS` | `200` / `25` | Размер пачки и TTL лока sweeper |
| `EMBEDDED_WORKER` | `false` | Запускать ARQ-воркер внутри процесса API |

## Миграции и CLI

```bash
alembic upgrade head                      # применить миграции
alembic revision --autogenerate -m "..."  # новая миграция (нужна доступная БД)
alembic upgrade head --sql                # offline-режим: печать SQL

python -m app.cli create-tenant "Acme Inc" [--key-name default]
python -m app.cli create-key <tenant_uuid> [--name secondary]
python -m app.cli list-tenants
```

## Тесты и линтер

```bash
pip install -r requirements-dev.txt
pytest -q          # 83 теста: юнит + API + воркер/движок доставки на SQLite + FakeRedis
ruff check app tests scripts alembic
```

Тесты не требуют PostgreSQL/Docker: БД — SQLite (aiosqlite) в tmp-файле, Redis — fakeredis, HTTP-отправка — httpx `MockTransport`, очередь — фейк. Покрыты подпись/шифрование, SSRF-валидация и DNS-pinning, security-заголовки, лимит тела, бэкофф, матчинг паттернов, auth/CRUD/валидация API, идемпотентность, replay, полный цикл доставки (успех, ошибки, таймауты, исчерпание попыток, авто-отключение, локи) и sweeper.

CI (`.github/workflows/ci.yml`) на каждый push/PR в `main` запускает `ruff check`, `pytest` (Python 3.11), аудит зависимостей `pip-audit` и скан Docker-образа через Trivy (HIGH/CRITICAL, только исправимые уязвимости). В репозитории включён Dependabot (`.github/dependabot.yml`) с еженедельными обновлениями pip-, GitHub Actions- и Docker-зависимостей; статус CI виден по бейджу в начале README.

## Деплой на Render (Blueprint)

`render.yaml` описывает: PostgreSQL (free), Render Key Value / Redis (free, `maxmemoryPolicy: noeviction`, `ipAllowList: []` — только внутренний доступ), Docker web-сервис `hookstream-api` с `healthCheckPath: /healthz` и `EMBEDDED_WORKER=true` (ARQ-воркер работает внутри процесса API, т.к. фоновые воркеры Render не входят в free-план).

1. Запушьте репозиторий на GitHub.
2. Render Dashboard → **New → Blueprint** → выберите репозиторий. Render создаст БД, Key Value и сервис; `DATABASE_URL`, `REDIS_URL` и `APP_SECRET` подставятся автоматически. `ENVIRONMENT=production`, поэтому `APP_SECRET` генерируется Render.
3. Миграции применяются в `CMD` контейнера (`alembic upgrade head && uvicorn ...`).
4. Создайте тенанта через Render Shell: `python -m app.cli create-tenant "Demo"`.
5. Swagger: `https://<service>.onrender.com/docs`.

Нюансы бесплатного плана: web-сервис засыпает без трафика (первый запрос дольше), бесплатный Redis — in-memory, без персистентности (данные теряются при рестарте; поэтому в платформе есть sweeper: после рестарта Redis он заново поставит в очередь все `pending`/`retrying` доставки из PostgreSQL). Для реальной нагрузки: `EMBEDDED_WORKER=false` + отдельный worker-сервис (закомментированный блок в конце `render.yaml`, требует платного инстанса) или собственный VPS с docker-compose.

## Структура проекта

```
app/
  config.py            # pydantic-settings, все настройки
  main.py              # create_app(), lifespan (Redis pool, EmbeddedWorker), роутеры
  cli.py               # admin CLI (тенанты и ключи)
  core/                # security (HMAC, Fernet), url_safety (SSRF), backoff, matching, locks,
                       # errors, logging (JSON), middleware (X-Request-ID, security headers, body limit)
  db/                  # base, models (SQLAlchemy 2.0), session
  schemas/             # Pydantic-схемы API
  services/            # endpoints, events, delivery_processor (движок доставки), sweeper
  worker/              # ARQ: queue, context, tasks, settings (WorkerSettings), embedded (воркер в API)
  api/                 # deps (auth, rate limit, пагинация), health, routes/{account,endpoints,events,deliveries}
alembic/               # env.py + versions/0001_initial.py
scripts/               # demo_receiver.py (приёмник с проверкой подписи), smoke_test.py (e2e)
tests/                 # pytest: core, api, delivery_processor, sweeper, conftest/helpers
Dockerfile, docker-compose.yml, render.yaml, requirements*.txt, pyproject.toml, .env.example
```

## Ограничения и идеи развития

- Один воркер-пул на очередь; при росте нагрузки — партиционирование очередей и отдельные пулы по тенантам.
- Нет веб-интерфейса и управления ключами через API (только CLI) — можно добавить `/v1/api-keys`.
- DNS-pinning закрывает rebinding для одного резолва: httpx соединяется с проверенным IP (с сохранением `Host` и SNI), но при смене IP у получателя доставка пойдёт на «старый» проверенный адрес до следующей попытки (новый резолв).
- Возможные расширения: подписи с несколькими активными секретами при ротации, фильтры по `tags`, dead-letter экспорт, метрики Prometheus, email/webhook-уведомления о падениях эндпоинтов.
