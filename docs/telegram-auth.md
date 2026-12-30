# Авторизация через Telegram (OpenID Connect)

Официальная документация Telegram: <https://core.telegram.org/bots/telegram-login> (Telegram Login / OpenID Connect).

Kino API поддерживает два режима доступа:

1. **Telegram OIDC** (`TELEGRAM_AUTH_ENABLED=true`, по умолчанию) — пользователи входят в личный кабинет через Telegram OpenID Connect, сами выпускают и отзывают API-ключи в `/account`. Доступны административные веб-страницы `/account` и `/admin/ips`.
2. **Статический API-ключ** (`TELEGRAM_AUTH_ENABLED=false`) — вход через Telegram отключён, Telegram-бот и домен не нужны. API работает по одному ключу из `API_KEYS` (или по ключу, созданному CLI в базе). Подходит для локального запуска, домашнего сервера и установок без собственного домена.

`DISABLE_API_AUTH=true` — отдельный локальный режим, который полностью отключает проверку API-ключей. Не используйте его на публичном сервере.

## Режим 1: вход через Telegram OIDC

Приложение использует официальный Telegram OpenID Connect (`https://oauth.telegram.org`) по схеме Authorization Code Flow с PKCE (`S256`). Отдельный процесс Telegram-бота не запускается, токен бота приложению не нужен: Telegram-бот нужен только как идентификатор приложения в `@BotFather`.

### Что понадобится

- PostgreSQL с применёнными миграциями `132_telegram_oidc.sql` и `133_service_api_keys.sql` (релизный образ применяет миграции при старте).
- HTTPS-адрес сайта, например `https://kino.example.com`. Для production Telegram требует HTTPS; обычный HTTP с `localhost` официально не поддерживается.
- Аккаунт в Telegram и доступ к `@BotFather`.

### Шаг 1. Создайте бота в @BotFather

1. Откройте `@BotFather` в Telegram и отправьте `/newbot`.
2. Укажите имя и username бота (username должен заканчиваться на `bot`).
3. По желанию установите аватар и описание бота. Рекомендуется, чтобы имя и аватар бота совпадали с названием и логотипом вашего сайта — это показывается пользователю в окне подтверждения входа.
4. Запускать бота или получать его токен для входа через OIDC не нужно. Можно использовать уже существующего бота.

### Шаг 2. Включите OpenID Connect в BotFather и зарегистрируйте Redirect URIs / Trusted Origins

1. Откройте Mini App `@BotFather`, выберите своего бота и откройте раздел **Login Widget** (в некоторых версиях BotFather он может называться **Bot Settings → Web Login**).
2. Если открылась старая страница Login Widget без Client ID и Redirect URIs, нажмите **Switch to OpenID Connect Login** и подтвердите переключение.

   > **Важно:** переключение необратимое — Telegram предупреждает, что действие навсегда отключает legacy Login Widget для этого бота. Если старый Login Widget ещё нужен на том же боте, создайте отдельного бота для OIDC. Для Kino API нужен только OIDC, поэтому существующего бота можно переключить.

3. После переключения появятся поля **Redirect URIs**, **Trusted Origins**, **Client ID**, **Client Secret**.
4. В разделе **Redirect URIs** нажмите **`+ Add a Redirect URI`** и добавьте точный callback URL:
   - `https://kino.example.com/api/auth/telegram/callback`.
5. В разделе **Trusted Origins** нажмите **`+ Add a Trusted Origin`** и добавьте origin сайта без пути и без завершающего `/`:
   - `https://kino.example.com`.
6. Если у вас несколько доменов или окружений (например, staging), добавьте пару Redirect URI + Trusted Origin для каждого.
7. Скопируйте **Client ID** и **Client Secret**. Client ID — это числовой Bot ID (часть токена бота до `:`), а Client Secret — отдельный секрет, **не токен бота**. Client Secret не передавайте в браузер и не коммитьте в Git. Если Secret скрыт, кнопка `Revoke to generate new secret` создаст новый, но старый перестанет работать.
8. В разделе **Login Widget → Advanced** оставьте алгоритм подписи `RS256` (по умолчанию) или выберите `ES256`. Не выбирайте `EdDSA` и `ES256K`: Telegram ограничивает их scope `openid` и отклоняет `profile`, а приложению нужны `profile`-claims (`id`, имя, username). Раздел **Native Login** для веб-входа не нужен.

> Telegram обрабатывает только заранее зарегистрированные адреса. Если callback отсутствует в Redirect URIs, origin отсутствует в Trusted Origins или адрес отличается хотя бы одним символом, Telegram вернёт `Bot domain invalid` / `redirect_uri mismatch`.

### Шаг 3. Настройте приложение

Добавьте в `config/kino.yml`:

```yaml
app:
  public_url: "https://kino.example.com"

telegram:
  auth_enabled: true
  oidc_client_id: "123456789"
  oidc_client_secret: "ваш-client-secret"
  admin_telegram_ids: "123456789"
  admin_usernames: ""
```

Или в `.env`:

```dotenv
PUBLIC_BASE_URL=https://kino.example.com
TELEGRAM_AUTH_ENABLED=true
TELEGRAM_OIDC_CLIENT_ID=123456789
TELEGRAM_OIDC_CLIENT_SECRET=replace-with-telegram-oidc-client-secret
COOKIE_SECURE=true
ALLOW_INSECURE_HTTP=false
```

Для доступа к административным функциям укажите `ADMIN_TELEGRAM_IDS` и/или `ADMIN_USERNAMES`. Администратор определяется только этими списками.

Примените миграции и пересоздайте `app` (без пересоздания зависимостей):

```bash
docker compose run --rm migrate
docker compose up -d --force-recreate --no-deps app
```

При использовании `config/kino.yml` его изменения app перечитывает примерно каждые 10 секунд; после изменения `.env` контейнер нужно пересоздать.

### Шаг 4. Проверьте вход

1. Откройте `/auth/login` и нажмите **«Войти через Telegram»**.
2. Браузер перейдёт на `https://oauth.telegram.org/auth` с параметрами `client_id`, `redirect_uri`, `state`, `code_challenge` (PKCE) и `scope=openid profile`.
3. Подтвердите вход в Telegram.
4. Telegram перенаправит на `/api/auth/telegram/callback?code=...&state=...`.
5. Приложение проверит `state`, обменяет код на `id_token` на `https://oauth.telegram.org/token`, проверит подпись `id_token` по JWKS Telegram (`https://oauth.telegram.org/.well-known/jwks.json`) и создаст сессию.
6. После входа вы попадёте в `/account`, где можно выпустить пользовательский API-ключ.

Запрашиваются только scopes `openid profile`: Telegram ID, имя, username и аватар. Номер телефона и доступ к перепискам не запрашиваются.

### Совместимость с существующими аккаунтами

- Аккаунты, созданные в предыдущих версиях, сохраняются: Telegram OIDC возвращает тот же числовой Telegram ID, поэтому аккаунт находится по `users.telegram_id`.
- Если у существующего аккаунта по какой-то причине не заполнен `telegram_id`, приложение выполнит прежний fallback-поиск по username.
- Идентификатор пользователя, выпущенные им API-ключи и активные сессии не меняются. После первого входа через OIDC обновляются только публичные поля профиля Telegram.

## Локальная разработка и отсутствие домена

### Поддерживает ли Telegram `localhost` / `127.0.0.1`?

Официальная документация Telegram Login/OIDC требует HTTPS и заранее зарегистрированные Redirect URIs / Trusted Origins. `localhost`, `127.0.0.1` и обычный HTTP не входят в поддерживаемый production-сценарий: `@BotFather` не принимает `localhost` как домен, а старые обходы через `/setdomain` и файл `hosts` относятся к legacy-виджету и не гарантируются для нового OIDC-потока.

Варианты для локальной разработки:

- **HTTPS-туннель с настоящим доменом** (Cloudflare Tunnel, ngrok, Caddy с локальным доверенным сертификатом и доменом из `hosts`). Укажите публичный HTTPS-адрес туннеля в `PUBLIC_BASE_URL`, добавьте его origin в Trusted Origins и `/api/auth/telegram/callback` в Redirect URIs в `@BotFather` и перезапустите/пересоздайте `app`.
- **Режим без Telegram-авторизации** — `TELEGRAM_AUTH_ENABLED=false` и статический API-ключ (см. ниже). Для локальной разработки это самый простой вариант.

### Google OAuth и `localhost`

Если вы планируете добавить вход через Google, у Google другой подход: для Web OAuth Google официально разрешает `http://localhost` и `http://127.0.0.1` (с портом) в Authorized JavaScript origins и Authorized redirect URIs как исключение из правила HTTPS; для desktop-приложений поддерживается loopback `http://127.0.0.1:<port>`. В этом проекте Google-авторизация не реализована — это только справка на будущее.

## Режим 2: без Telegram-авторизации (статический ключ)

Этот режим не требует Telegram-бота, домена, HTTPS и OIDC-переменных. На странице `/auth/login` отображается сообщение, что вход через Telegram отключён.

### 1. Включите режим

В `config/kino.yml`:

```yaml
telegram:
  auth_enabled: false
```

Или в `.env`:

```dotenv
TELEGRAM_AUTH_ENABLED=false
```

`TELEGRAM_OIDC_CLIENT_ID` и `TELEGRAM_OIDC_CLIENT_SECRET` в этом режиме не обязательны.

### 2. Сгенерируйте статический API-ключ

```bash
npm run key:generate
```

Команда выводит ключ с префиксом `KinoAPI` и готовые фрагменты для `config/kino.yml` и `.env`. Можно также вызвать напрямую:

```bash
node scripts/api-key.mjs generate
node scripts/api-key.mjs generate --prefix KinoAPI --json
```

В `config/kino.yml`:

```yaml
app:
  api:
    keys:
      - "KinoAPI..."
```

Или в `.env`:

```dotenv
API_KEYS=KinoAPI...
```

В этом режиме удобно использовать один статический ключ. Он передаётся в заголовке `Authorization: Bearer <key>` или `X-API-Key: <key>` и подчиняется лимитам из окружения:

- `API_RATE_LIMIT_PER_SECOND` — базовый лимит запросов на IP в секунду;
- `IP_RATE_LIMIT_BURST` — короткий burst;
- `IP_AUTO_BAN_AFTER`, `IP_AUTO_BAN_WINDOW_MINUTES`, `IP_AUTO_BAN_MINUTES` — авто-бан при устойчивом превышении.

`PUBLIC_BASE_URL` всё равно нужен приложению для ссылок и метаданных; для локального/LAN-запуска можно указать `http://127.0.0.1:3000` или `http://192.168.1.10:3000` и включить `ALLOW_INSECURE_HTTP=true`.

В этом режиме веб-панель `/account` и `/admin/ips` по сессии недоступны (вход отключён). Административные API-маршруты `/api/admin/*` по-прежнему доступны с мастер-ключом из `API_KEYS`.

## Команда создания ключа сразу в базе

Команда `create` генерирует ключ с префиксом `KinoAPI`, сохраняет в `user_api_keys` только его SHA-256-хеш и печатает сам ключ один раз. Ключ не нужно добавлять в `.env`.

```bash
npm run key:create -- --name "Parser" --limit 8
```

Или напрямую:

```bash
node scripts/api-key.mjs create --name "Parser" --limit 8
```

Параметры:

- `--name <name>` — название ключа (по умолчанию `CLI key`);
- `--limit <1..30>` — индивидуальный лимит запросов в секунду; если не указан, используется `API_RATE_LIMIT_PER_SECOND`;
- `--user <id|@username>` — привязать ключ к существующему пользователю (`users.id`, username или Telegram username);
- `--prefix <prefix>` — изменить префикс ключа (по умолчанию `KinoAPI`);
- `--json` — вывести результат в JSON.

Без `--user` ключ привязывается к локальному сервисному пользователю (`users.is_service = true`, миграция `133`). Такой пользователь не может войти через Telegram и нужен только для владения ключами. Один сервисный пользователь переиспользуется для всех CLI-ключей.

Запуск внутри Docker:

```bash
docker compose exec app node scripts/api-key.mjs create --name "Parser"
# или, если app ещё не запущен:
docker compose run --rm --no-deps app node scripts/api-key.mjs create --name "Parser"
```

После создания ключ сразу можно использовать:

```bash
curl -H "Authorization: Bearer KinoAPI..." \
  "https://kino.example.com/api/v1/stats"
```

Перед созданием ключа должна быть применена миграция `133_service_api_keys.sql` (в релизном образе миграции применяются при старте).

## Переменные и конфигурация

| Переменная | YAML | По умолчанию | Назначение |
| --- | --- | --- | --- |
| `TELEGRAM_AUTH_ENABLED` | `telegram.auth_enabled` | `true` | Включить вход через Telegram OIDC. `false` — только статический ключ |
| `TELEGRAM_OIDC_CLIENT_ID` | `telegram.oidc_client_id` | — | Client ID из `@BotFather` → Login Widget |
| `TELEGRAM_OIDC_CLIENT_SECRET` | `telegram.oidc_client_secret` | — | Client Secret для серверного обмена кода |
| `PUBLIC_BASE_URL` | `app.public_url` | — | Публичный адрес сайта; из него строится redirect URI |
| `API_KEYS` | `app.api.keys` | — | Статические ключи (обычно один в режиме без Telegram) |
| `API_RATE_LIMIT_PER_SECOND` | `app.api.rate_limit_per_second` | `8` | Базовый лимит запросов на IP в секунду |
| `ADMIN_TELEGRAM_IDS` | `telegram.admin_telegram_ids` | — | Telegram ID администраторов |
| `ADMIN_USERNAMES` | `telegram.admin_usernames` | — | Username администраторов |
| `COOKIE_SECURE` | `app.api.cookie_secure` | `true` | Secure-cookie сессии и state |
| `ALLOW_INSECURE_HTTP` | `app.api.allow_insecure_http` | `false` | Разрешить HTTP в production (только локально/LAN) |

## Безопасность

- Client Secret хранится только на сервере и используется в Basic Authorization при обмене кода на токен.
- `state` генерируется случайно, хранится в базе только как SHA-256-хеш, одноразовый и привязан к HttpOnly/SameSite=Lax cookie.
- PKCE `code_verifier` хранится только в БД до 10 минут и удаляется после использования.
- Подпись `id_token` проверяется по JWKS Telegram; проверяются `iss`, `aud`, `exp`, `iat`, `nbf`, наличие `id` и `sub`.
- Ключи, созданные CLI, хранятся в базе только в виде хеша; полный ключ показывается один раз. Префикс `KinoAPI` и старый префикс пользовательских ключей `kino_live_` поддерживаются.
- Не коммитьте `.env`, `config/kino.yml`, Client Secret и сгенерированные API-ключи.

## Решение проблем

| Симптом | Причина и решение |
| --- | --- |
| `TELEGRAM_OIDC_CLIENT_ID is missing/placeholder` | При `TELEGRAM_AUTH_ENABLED=true` заполните OIDC-переменные или включите режим без Telegram (`TELEGRAM_AUTH_ENABLED=false`). |
| В BotFather нет полей Redirect URIs / Client ID / Client Secret | Бот ещё на старом Login Widget. Откройте **Login Widget** (или **Bot Settings → Web Login**) и нажмите **Switch to OpenID Connect Login**; переключение необратимое. |
| Ошибка `invalid_scope` / в `id_token` нет `id` и `profile` | В **Login Widget → Advanced** выбран `EdDSA` или `ES256K`. Верните `RS256` (или `ES256`). |
| `Bot domain invalid` | Origin не добавлен в Trusted Origins или redirect URI не добавлен в Redirect URIs в `@BotFather` → Login Widget, либо `PUBLIC_BASE_URL` не совпадает со схемой/доменом/портом. |
| `redirect_uri mismatch` | Redirect URI в `@BotFather` → Login Widget → Redirect URIs должен точно совпадать с `${PUBLIC_BASE_URL}/api/auth/telegram/callback`. |
| Ошибка `state` / `telegram_expired` | Истекли 10 минут, страница входа открыта в другом браузере или state уже использован. Начните вход заново. |
| Вход не появляется на `/auth/login` | Проверьте `TELEGRAM_AUTH_ENABLED` (должно быть `true`) и перечитайте `config/kino.yml` или пересоздайте `app` после `.env`. |
| Ключ из CLI не работает | Убедитесь, что миграция `133` применена, ключ начинается с `KinoAPI`, не отозван и передаётся в `Authorization`/`X-API-Key`. |
| Ошибка миграции при `key:create` | Запустите `docker compose run --rm migrate` или `npm run migrate`, затем повторите команду. |
| Локальный домен не принимается Telegram | Используйте HTTPS-туннель с реальным доменом или режим `TELEGRAM_AUTH_ENABLED=false`. |

Логи приложения помогут найти причину:

```bash
docker compose logs --tail=200 app
```
