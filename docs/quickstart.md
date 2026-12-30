# Быстрый старт

## Для пользователя API

### 1. Получите ключ

Откройте сайт вашего экземпляра и войдите через Telegram:

1. `/auth/login` — вход.
2. Нажмите «Войти через Telegram»: откроется страница Telegram OIDC.
3. Подтвердите вход в Telegram — сайт получит только Telegram ID и публичные данные профиля.
4. В `/account` выпустите API-ключ.

Ключ показывается один раз. Сохраните его в менеджере секретов. Пользовательский ключ имеет префикс `kino_live_`; ключи, созданные CLI, — префикс `KinoAPI`.

Авторизация используется только для входа. Она не создаёт, не показывает и не отзывает API-ключи; выпуск и отзыв выполняются в `/account`. Ранее созданные аккаунты сохраняются: вход привязывается по тому же Telegram ID. Если Telegram-авторизация не нужна, установите `TELEGRAM_AUTH_ENABLED=false` и используйте один статический ключ из `API_KEYS` (см. [Авторизация Telegram](telegram-auth.md)).

Если экземпляр работает с `DISABLE_API_AUTH=true`, ключ не требуется. Этот режим предназначен только для локальной среды.

### 2. Передайте ключ

Поддерживаются два заголовка:

```http
Authorization: Bearer kino_live_...
```

```http
X-API-Key: kino_live_...
```

Ключ из `API_KEYS` (мастер-ключ) даёт полный доступ к обычным методам API и административным маршрутам. Не используйте мастер-ключ в клиентских приложениях.

### 3. Выполните запрос

```bash
export API_BASE="https://api.example.com"
export API_KEY="kino_live_..."

curl -s "$API_BASE/api/v1/titles/by/imdb/tt0137523" \
  -H "Authorization: Bearer $API_KEY" \
  -H "Accept-Language: ru"
```

Публичный поиск подсказок не требует ключа:

```bash
curl -s "$API_BASE/api/v1/search/suggest?q=matrix&limit=5"
```

Пакетный запрос:

```bash
curl -s -X POST "$API_BASE/api/v1/titles/batch" \
  -H "Authorization: Bearer $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"items":[{"source":"imdb","id":"tt0137523"},{"source":"tmdb","id":"550","type":"movie"}]}'
```

### 4. Изучите методы

- `/docs` — интерактивная документация с примерами.
- `/openapi.json` — спецификация OpenAPI 3.1.
- [API](api.md) — авторизация, лимиты, локализация и список методов.

## Для администратора

### Требования

- Linux-сервер с Docker Engine и Docker Compose v2;
- не менее 4 ядер и 16 ГБ RAM для конфигурации из примера (параметры PostgreSQL рассчитаны на такой объём);
- свободное дисковое пространство под базу, дампы и резервные копии;
- доступ к полному дампу каталога.

### 1. Подготовьте файлы

```bash
git clone https://github.com/nikitagk22/kino-api.git
cd kino-api

cp config/kino.example.yml config/kino.yml
cp .env.example .env
cp docker-compose.example.yml docker-compose.yml
chmod 640 config/kino.yml
sudo chgrp "${WORKER_GID:-1000}" config/kino.yml
chmod 600 .env
```

`config/kino.yml` — основной файл настроек. `.env` — для Compose
(`POSTGRES_*`, порты, bind-адреса) и как fallback. Если ключ есть в обоих
местах, побеждает YAML.

Минимально нужно изменить:

- `DB_PASSWORD` — надёжный пароль;
- `API_KEYS` — статический API-ключ (сгенерируйте `npm run key:generate` и вставьте ключ в конфиг; в режиме Telegram-авторизации он также используется как мастер-ключ);
- `PUBLIC_BASE_URL` — адрес, по которому доступен API; `https://example.com` — placeholder. Для доступа по IP используйте `http://IP:PORT` и `ALLOW_INSECURE_HTTP=true`. Для Telegram-авторизации нужен HTTPS-домен;
- `TELEGRAM_AUTH_ENABLED=true` и `TELEGRAM_OIDC_CLIENT_ID`, `TELEGRAM_OIDC_CLIENT_SECRET` (credentials из `@BotFather` → Login Widget), если нужен вход через Telegram; для режима без Telegram установите `TELEGRAM_AUTH_ENABLED=false`;
- ключи провайдеров: `TMDB_API_KEY`, `KP_API_KEY`, `OMDB_API_KEY`, `INTRODB_API_KEYS` и другие; если ключей нет, оставьте `LAZY_CACHE_ENABLED=false`;
- `APP_BIND_ADDRESS`, `DB_BIND_ADDRESS` и `NGINX_HTTP_PORT` при необходимости;
- в `config/kino.yml` — `providers.*.enabled` и `workers.*.enabled` для вашего сценария.

Для локального запуска без TLS дополнительно установите `COOKIE_SECURE=false` и `ALLOW_INSECURE_HTTP=true`. В production эти значения должны оставаться `true` и `false` соответственно.

Проверьте конфигурацию:

```bash
python3 -m pip install pyyaml
python3 scripts/kino_config.py --check
docker compose config >/dev/null && echo OK
```

### 2. Запустите базу

```bash
docker compose up -d db
```

Если база уже создавалась и вы хотите начать с чистого состояния, используйте пустой том. Команда ниже удаляет данные и допустима только для новой установки:

```bash
docker compose down
rm -rf postgres_data
docker compose up -d db
```

### 3. Восстановите дамп

Скачайте полный дамп и манифест. Для публичного экземпляра используйте `https://kinoapi.lampac.dev`; для своего экземпляра замените адрес:

```bash
curl -fLO https://kinoapi.lampac.dev/downloads/catalog/latest.sql.gz
curl -fLO https://kinoapi.lampac.dev/downloads/catalog/manifest.json
```

Проверьте контрольную сумму:

```bash
sha256sum latest.sql.gz
# macOS:
# shasum -a 256 latest.sql.gz
```

Сравните значение с полем `sha256` в `manifest.json`.

Восстановите дамп в пустую базу:

```bash
gunzip -c latest.sql.gz | docker compose exec -T db sh -c \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1'
```

Проверка:

```bash
docker compose exec -T db sh -c \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT count(*) FROM titles;"'
```

Дамп уже содержит схему и таблицу `api_migrations`. Применять старые миграции после восстановления не нужно. На пустой базе приложение не запустится: миграции не создают базовую схему с нуля.

### 4. Запустите API

```bash
docker compose up -d --build app nginx
```

Проверка:

```bash
curl -fsS http://127.0.0.1:3000/health >/dev/null && echo OK
curl -fsS http://127.0.0.1:3000/status >/dev/null && echo OK
```

`nginx` слушает адрес из `APP_BIND_ADDRESS` и порт из `NGINX_HTTP_PORT`. По умолчанию это `127.0.0.1:3000`. Для внешнего доступа поставьте перед ним reverse proxy с TLS (настройка доверенного прокси — в [deployment.md](deployment.md#tls-и-внешний-адрес)) или измените привязку осознанно. Не публикуйте `app:3000` напрямую.

### Обновления с публичного сервера

Синхронизация по умолчанию выключена. Если не хотите поднимать свой источник,
можно включить импорт с публичного экземпляра проекта. API-ключ не нужен:

```dotenv
CATALOG_SYNC_ENABLED=true
CATALOG_SYNC_ROLE=import
CATALOG_SYNC_IMPORT_ENABLED=true
CATALOG_SYNC_SOURCE_URL=https://kinoapi.lampac.dev/downloads/catalog/updates
CATALOG_SYNC_SOURCE_KEY=
```

`CATALOG_SYNC_BASE_DATE`, `CATALOG_SYNC_BASE_SEQ` и `CATALOG_SYNC_BASE_SOURCE_ID` возьмите из манифеста дампа:

```bash
curl -fsSL https://kinoapi.lampac.dev/downloads/catalog/manifest.json \
  | python3 -c 'import json,sys; c=json.load(sys.stdin)["catalog_sync"]; print("CATALOG_SYNC_BASE_DATE=" + c["base_date"]); print("CATALOG_SYNC_BASE_SEQ=" + str(c["base_seq"])); print("CATALOG_SYNC_BASE_SOURCE_ID=" + c["source_id"])'
```

Запустите импорт:

```bash
docker compose --profile sync-import up -d
```

Импорт применяет недостающие файлы сразу после старта и далее каждый час. Проверка:

```bash
curl -fsS https://kinoapi.lampac.dev/downloads/catalog/updates/manifest.json >/dev/null && echo OK
docker compose --profile sync-import logs -f catalog-sync-import
```

`/api/v1/catalog-sync/` — приватный API источника, для публичного зеркала он не нужен. На цели не запускайте `sync-export` и воркеры пополнения.

### 5. Включите нужные профили

Без профиля запускаются `db`, `app`, `nginx`, а также одноразовый `migrate` (применяет миграции при необходимости). Остальные сервисы включаются профилями:

```bash
# воркеры пополнения каталога
docker compose --profile updater up -d

# обслуживание и резервные копии
docker compose --profile maintenance up -d

# синхронизация каталога
docker compose --profile sync-export up -d
docker compose --profile sync-import up -d

# публикация полного дампа
docker compose --profile public-dump up -d
```

Не включайте `updater` на целевом узле, если каталог пополняется на источнике. Подробнее: [Воркеры](workers.md).

### 6. Настройте авторизацию

Полная пошаговая инструкция с двумя режимами (Telegram OIDC и статический ключ без Telegram) находится в [docs/telegram-auth.md](telegram-auth.md).

Коротко:

**Telegram OIDC (`TELEGRAM_AUTH_ENABLED=true`)** — нужен HTTPS-домен и бот в `@BotFather`:

1. В `@BotFather` → Mini App выберите бота (или создайте через `/newbot`) и откройте **Login Widget** (в некоторых версиях **Bot Settings → Web Login**). Если виден старый виджет, нажмите **Switch to OpenID Connect Login** и подтвердите — переключение необратимое.
2. После появления полей OIDC: в **Redirect URIs** нажмите `+ Add a Redirect URI` и добавьте `https://example.com/api/auth/telegram/callback`; в **Trusted Origins** нажмите `+ Add a Trusted Origin` и добавьте `https://example.com`.
3. Скопируйте **Client ID** и **Client Secret** в `config/kino.yml` или `.env` (`TELEGRAM_OIDC_CLIENT_ID`, `TELEGRAM_OIDC_CLIENT_SECRET`). В **Login Widget → Advanced** оставьте `RS256` или `ES256` (не `EdDSA`/`ES256K`).
4. Убедитесь, что `PUBLIC_BASE_URL` совпадает с Trusted Origin и использует HTTPS, а `COOKIE_SECURE=true`.
5. При необходимости укажите `ADMIN_TELEGRAM_IDS` / `ADMIN_USERNAMES`.
6. Проверьте вход на `/auth/login`; после подтверждения в Telegram откроется `/account`.

**Без Telegram (`TELEGRAM_AUTH_ENABLED=false`)** — домен и бот не нужны:

```bash
npm run key:generate
```

Вставьте выведенный ключ `KinoAPI...` в `config/kino.yml` (`app.api.keys`) или `.env` (`API_KEYS`), установите `TELEGRAM_AUTH_ENABLED=false`. API будет работать по этому ключу с лимитом из `API_RATE_LIMIT_PER_SECOND`.

После изменения `.env` пересоздайте `app` — `docker restart` не подхватывает `env_file`:

```bash
docker compose up -d --force-recreate --no-deps --scale app=2 app
```

Пересобирать образ не нужно: параметры авторизации читаются в runtime. Если используется `config/kino.yml`, app перечитывает его автоматически примерно каждые 10 секунд.

Дополнительно можно создать ключ сразу в базе (с префиксом `KinoAPI`, он не записывается в `.env`):

```bash
npm run key:create -- --name "Parser" --limit 8
```

### Админ-панель

Администратор определяется только списками `ADMIN_TELEGRAM_IDS` и `ADMIN_USERNAMES` из `config/kino.yml` или `.env`; встроенного hardcoded-админа нет. После входа через Telegram администратору доступны:

- `/account` — управление API-ключами, включая ключи других пользователей;
- `/admin/ips` — просмотр и разблокировка IP.

Мастер-ключ `API_KEYS` даёт доступ к API-маршрутам `/api/admin/*`, но для веб-панели нужны env-списки. В режиме `TELEGRAM_AUTH_ENABLED=false` веб-панель по сессии недоступна; используйте ключ из `API_KEYS`.

## Что дальше

- [Развертывание](deployment.md) — полный сценарий, обновление и откат.
- [Конфигурация](configuration.md) — переменные окружения.
- [Данные и обновления](data.md) — дамп, манифест и синхронизация.
- [Эксплуатация](operations.md) — мониторинг, логи и резервные копии.
