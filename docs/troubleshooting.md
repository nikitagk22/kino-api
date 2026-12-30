# Решение проблем

## Приложение не запускается

Проверьте контейнеры и логи:

```bash
docker compose ps
docker compose logs --tail=200 app
docker compose config >/dev/null
```

Типовые причины:

| Симптом | Причина | Решение |
| --- | --- | --- |
| `DATABASE_URL is missing` | Нет строки подключения | Проверьте `.env` и `DATABASE_URL` |
| `Invalid URL` или `TypeError` при разборе URL | Не задан или неверен `PUBLIC_BASE_URL` | Укажите корректный URL в `PUBLIC_BASE_URL` |
| `ECONNREFUSED` | База не запущена или неверный хост | `docker compose up -d db`, проверьте `DB_HOST` |
| `password authentication failed` | Пароль не совпадает | Проверьте `DB_PASSWORD` и том базы |
| `relation "..." does not exist` | Дамп не восстановлен | Восстановите полный дамп |
| `port is already allocated` | Порт занят | Измените `NGINX_HTTP_PORT` или `DB_PORT` |
| `Runtime configuration is invalid: ... placeholder` | В `.env` остались значения `replace-with-*` / `change-me` или не заполнены OIDC-переменные при `TELEGRAM_AUTH_ENABLED=true` | Сгенерируйте `API_KEYS` (`npm run key:generate`), заполните OIDC-переменные или включите `TELEGRAM_AUTH_ENABLED=false`; проверьте остальные обязательные секреты |

После изменения `.env` перезапустите сервисы:

```bash
docker compose up -d --force-recreate app nginx
```

## Ошибка восстановления дампа

### `relation ... already exists`

Дамп восстанавливается только в пустую базу. Для новой установки:

```bash
docker compose down
rm -rf postgres_data
docker compose up -d db
```

Команда удаляет данные. На действующей установке используйте резервную копию и отдельную базу.

### `role "..." does not exist`

Используйте пользователя, созданного контейнером:

```bash
docker compose exec -T db sh -c \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1'
```

### `No space left on device`

Проверьте место:

```bash
df -h
docker system df
```

Освободите место или перенесите `postgres_data`, `backups` и `public-dumps` на отдельный диск.

## API возвращает 401

Проверьте:

- заголовок `Authorization: Bearer <key>` или `X-API-Key: <key>`;
- ключ не содержит пробелов и переносов строк;
- пользовательский ключ (`kino_live_...`) или CLI-ключ (`KinoAPI...`) не отозван и существует в `user_api_keys`;
- мастер-ключ/статический ключ входит в `API_KEYS` или сгенерирован с помощью `npm run key:generate`;
- при `TELEGRAM_AUTH_ENABLED=false` используется статический ключ из `API_KEYS`;
- `DISABLE_API_AUTH=false` в production.

```bash
curl -i "$API_BASE/api/v1/stats" \
  -H "Authorization: Bearer $API_KEY"
```

Для публичного метода `search/suggest` ключ не нужен. Если он возвращает `401`, проверьте, не изменён ли маршрут или nginx.

## API возвращает 403

Возможные причины:

- метод требует мастер-ключ;
- `CATALOG_SYNC_SERVER_ENABLED=false`;
- IP заблокирован после превышения лимита;
- nginx запрещает доступ к служебному маршруту.

Проверьте:

```bash
docker compose logs --tail=100 nginx
docker compose logs --tail=100 app
```

Для синхронизации проверьте `allow`/`deny` в `nginx/nginx.conf` и `CATALOG_SYNC_EXPORT_KEY`.

## API возвращает 429

Это ограничение частоты. Проверьте заголовки:

```bash
curl -i "$API_BASE/api/v1/stats" -H "Authorization: Bearer $API_KEY"
```

- `X-RateLimit-Limit` — базовый лимит;
- `X-RateLimit-Remaining` — остаток;
- `Retry-After` — пауза.

Снизьте параллелизм клиента или увеличьте `API_RATE_LIMIT_PER_SECOND`. Не отключайте лимиты для публичного API.

При устойчивом превышении IP может быть заблокирован на `IP_AUTO_BAN_MINUTES`. Проверьте:

```sql
SELECT ip, requests, banned_until, ban_reason
FROM ip_rate_limits
WHERE banned_until > NOW()
ORDER BY banned_until DESC;
```

Разблокировка:

```sql
UPDATE ip_rate_limits
SET banned_until = NULL, ban_reason = NULL, banned_at = NULL, banned_by = NULL,
    blocked_until = NULL, over_limit_requests = 0,
    over_limit_window_started_at = NOW()
WHERE ip = '<ip>';
```

## API возвращает 503

Проверьте базу и пул подключений:

```bash
docker compose exec -T db sh -c \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT count(*) FROM pg_stat_activity;"'
docker compose logs --tail=200 app
```

Если подключений слишком много:

- уменьшите `DB_POOL_MAX`;
- уменьшите `APP_REPLICAS`;
- увеличьте `max_connections` PostgreSQL;
- проверьте долгие транзакции.

```sql
SELECT pid, state, now() - query_start AS duration, query
FROM pg_stat_activity
WHERE datname = current_database()
ORDER BY duration DESC;
```

## nginx возвращает 502

`app` не прошёл healthcheck или недоступен:

```bash
docker compose ps
docker compose logs --tail=200 app
docker compose logs --tail=200 nginx
curl -i http://127.0.0.1:3000/health
```

Проверьте, что контейнер `app` запущен и слушает порт `3000` внутри сети Compose. После изменения образа:

```bash
docker compose up -d --build app nginx
```

## Страница `/docs` не открывается

Проверьте `PUBLIC_BASE_URL`. Он используется для формирования примеров и OpenAPI:

```bash
docker compose exec app printenv PUBLIC_BASE_URL
```

Значение должно быть корректным URL без завершающего слэша:

```dotenv
PUBLIC_BASE_URL=https://example.com
```

## Telegram-вход не работает

Вход использует Telegram OpenID Connect (`https://oauth.telegram.org`), отдельный контейнер бота не нужен. Проверьте:

- `TELEGRAM_AUTH_ENABLED=true` (если нужен вход через Telegram);
- в `@BotFather` → Login Widget бот переключён кнопкой **Switch to OpenID Connect Login** (иначе не будет Client ID/Secret и Redirect URIs);
- `TELEGRAM_OIDC_CLIENT_ID` и `TELEGRAM_OIDC_CLIENT_SECRET` заполнены реальными значениями из `@BotFather` → Login Widget;
- в **Login Widget → Advanced** выбран `RS256` или `ES256` (не `EdDSA`/`ES256K`, иначе Telegram отклоняет scope `profile`);
- `PUBLIC_BASE_URL` совпадает с origin сайта и использует HTTPS в production;
- в `@BotFather` → Login Widget добавлены origin сайта в **Trusted Origins** и точный callback `https://<domain>/api/auth/telegram/callback` в **Redirect URIs**;
- миграции `132_telegram_oidc.sql` и `133_service_api_keys.sql` применены (таблица `telegram_oidc_states` и колонка `users.is_service` существуют);
- время на сервере синхронизировано (проверяются `iat`/`exp` ID token);
- в логах `app` нет ошибок `Telegram OIDC start failed` / `Telegram OIDC callback failed`.

```bash
docker compose logs --tail=200 app
docker compose exec db psql -U "$DB_USER" -d "$DB_NAME" -c '\d telegram_oidc_states'
```

Если Telegram вернул `Bot domain invalid` или `redirect_uri` отклонён, проверьте Trusted Origins, Redirect URIs и точное совпадение схемы, домена, порта и пути callback. Если вход отменён или `state` истёк, начните заново с `/auth/login`. Локальный `localhost`/`127.0.0.1` официально не поддерживается новым Telegram OIDC — используйте HTTPS-туннель или режим `TELEGRAM_AUTH_ENABLED=false` со статическим ключом. Подробнее: [Авторизация Telegram](telegram-auth.md).

## Воркер не выполняется

Проверьте:

- профиль запущен;
- расписание и часовой пояс;
- обязательные переменные;
- ключи провайдера;
- логи контейнера.

```bash
docker compose --profile updater ps
docker compose --profile updater logs --tail=200 metadata-worker
```

Если профиль запущен вручную, фактическую работу определяет
`config/kino.yml`: `workers.*.enabled`. Выключенные воркеры остаются в режиме
ожидания. Включайте профиль только на узле, который должен пополнять каталог.

## Воркер падает с ошибкой ключа

Проверьте переменные:

```bash
docker compose --profile updater exec metadata-worker printenv TMDB_API_KEY
```

Пустые или заполненные значения из `.env.example` не работают. Для каждого воркера нужен соответствующий ключ.

## Синхронизация не применяет файлы

Проверьте:

1. `CATALOG_SYNC_ENABLED=true`.
2. `CATALOG_SYNC_IMPORT_ENABLED=true`.
3. `CATALOG_SYNC_SOURCE_URL` указывает на `/api/v1/catalog-sync` или на статическое зеркало `/downloads/catalog/updates`.
4. Для приватного API `CATALOG_SYNC_SOURCE_KEY` совпадает с ключом источника; для публичного зеркала ключ пустой.
5. `CATALOG_SYNC_BASE_DATE`, `CATALOG_SYNC_BASE_SEQ`, `CATALOG_SYNC_BASE_SOURCE_ID` взяты из манифеста дампа.
6. `schema_hash` цели совпадает с источником.
7. Цель не отстала больше retention.

Логи:

```bash
docker compose --profile sync-import logs -f catalog-sync-import
```

Типовые ошибки:

| Ошибка | Причина |
| --- | --- |
| `target has no applied sync files` | Не задан `CATALOG_SYNC_BASE_DATE` |
| `schema hash mismatch` | Схема цели не совпадает с источником |
| `source id mismatch` | Сменился источник или база пересоздана |
| `gap` | Цель отстала, файлы удалены по retention |
| `401` | Неверный `CATALOG_SYNC_SOURCE_KEY` (только для приватного API) |
| `403` | Закрыт доступ в nginx или `CATALOG_SYNC_SERVER_ENABLED=false` |
| `429` | Источник ограничил частоту; импортёр повторяет автоматически. При постоянных `429` увеличьте `API_RATE_LIMIT_PER_SECOND` на источнике. |

При разрыве истории восстановите свежий полный дамп и заново задайте `CATALOG_SYNC_BASE_*`.

## Синхронизация не создаёт outbox

Проверьте:

- триггеры установлены;
- capture включён;
- изменения действительно происходят в каталоговых таблицах;
- `kino.catalog_sync_applying` не установлен вручную.

```bash
docker compose --profile sync-export run --rm catalog-sync-export \
  --role export --install-triggers

docker compose --profile sync-export run --rm catalog-sync-export \
  --role export --enable-capture
```

Проверка:

```sql
SELECT count(*) FROM catalog_sync_outbox;
```

## Удаление не доехало до цели

Проверьте:

- в outbox есть `operation='delete'`;
- политика таблицы — `source_wins`;
- экспорт создал файл с удалением;
- цель применила файл;
- строка отсутствует в целевой базе.

```sql
SELECT * FROM catalog_sync_outbox
WHERE operation = 'delete'
ORDER BY changed_at DESC
LIMIT 20;
```

Не используйте `TRUNCATE` для очистки каталога. Он блокируется, а при обходе блокировки не создаёт записей outbox.

## Публичный дамп не публикуется

Проверьте:

```bash
docker compose --profile public-dump logs --tail=200 public-dump
```

Типовые причины:

- `PUBLIC_DUMP_ENABLED=false`;
- неверный SSH-ключ;
- неверный `known_hosts`;
- нет прав на удалённый каталог;
- нет места на диске;
- ошибка `pg_dump`.

Проверьте вручную:

```bash
docker compose --profile public-dump run --rm public-dump --once
```

## Резервная копия не восстанавливается

Проверьте файл:

```bash
docker compose exec -T db sh -c \
  'pg_restore --list' < backups/kino-api-YYYYMMDDTHHMMSSZ.dump | head
```

Если `pg_restore` недоступен в контейнере, используйте клиент той же мажорной версии, что и сервер. Не восстанавливайте копию поверх базы без `--clean` и предварительной копии.

## Приложение работает медленно

Проверьте:

- `docker stats --no-stream`;
- свободное место;
- долгие запросы в `pg_stat_activity`;
- размер кешей и таблиц;
- количество реплик и `DB_POOL_MAX`;
- таймауты провайдеров;
- `nginx` логи.

Для диагностики используйте `X-Request-Id` из ответа и ищите его в логах `app`.

## Сборка падает

Проверьте:

```bash
npm ci
npx tsc --noEmit
npm run build
```

Docker-сборка использует `.env.example` как временный `.env`. Если `.env.example` содержит синтаксически неверное значение, сборка может упасть. Проверьте:

```bash
docker compose build app
```

## Полезные команды

```bash
docker compose ps
docker compose config
docker compose logs --tail=200 app nginx
docker compose exec -T db sh -c 'pg_isready -U "$POSTGRES_USER"'
docker stats --no-stream
df -h
```

Если проблема не решается, приложите к обращению:

- версию кода;
- `docker compose config` без секретов;
- `X-Request-Id`;
- фрагмент логов без ключей и персональных данных;
- описание шагов воспроизведения.
