# Kino API

Каталог фильмов, сериалов, аниме, персон, сезонов и эпизодов с публичным JSON API, PostgreSQL и фоновым обогащением данных.

![Next.js](https://img.shields.io/badge/Next.js-16-000000?logo=nextdotjs&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)

Проект состоит из API на Next.js, схемы PostgreSQL, набора Python-воркеров для пополнения каталога, входа через Telegram (OpenID Connect), а также механизмов публикации полного дампа и обновлений каталога два раза в день.

## Публичный экземпляр

- API: https://kinoapi.lampac.dev
- Полный дамп: https://kinoapi.lampac.dev/downloads/catalog/latest.sql.gz
- Манифест: https://kinoapi.lampac.dev/downloads/catalog/manifest.json
- Исходный код: https://github.com/nikitagk22/kino-api

Для собственного экземпляра используйте инструкции ниже; данные можно восстановить из публичного дампа.

## Возможности

- карточки фильмов и сериалов: названия, описания, жанры, страны, рейтинги, постеры, трейлеры, премьеры и сборы;
- сезоны, эпизоды, расписание выхода и тайминги заставок, рекапов и титров;
- персоны, фильмографии и состав съёмочных групп;
- аниме: Shikimori, MyAnimeList, AniDB, AniList, TVDB, Kitsu и маппинги сезонов;
- поиск, фильтры, подборки, рекомендации и лента изменений;
- локализация ответов на русский и английский язык;
- публичный PostgreSQL-дамп и инкрементальные обновления каталога;
- фоновые воркеры TMDB, Кинопоиска, IMDb, OMDb, IntroDB, SkipDB, AniSkip и Alloha;
- расширенный ID-маппинг: TVDB/TVmaze из TMDB/DINS/Wikidata и аниме-оверлеи animeApi/Kitsu/Trakt с проверкой конфликтов;
- устойчивый общий HTTP-слой и многоуровневая политика кеша (TTL ±10%, stale-if-error/stale-while-revalidate, refresh-ahead, отрицательный кеш, общий single-flight и версия namespace);
- Telegram-авторизация через OpenID Connect (или режим со статическим API-ключом без Telegram); API-ключи в личном кабинете и через CLI; админ-панель `/account` и `/admin/ips`.

## Документация

| Раздел | Содержание |
| --- | --- |
| [Быстрый старт](docs/quickstart.md) | Первый запрос к API и запуск собственного экземпляра |
| [Архитектура](docs/architecture.md) | Компоненты, роли узлов и потоки данных |
| [Развертывание](docs/deployment.md) | Подготовка сервера, восстановление дампа, запуск и обновление |
| [Конфигурация](docs/configuration.md) | `config/kino.yml`, переменные окружения и профили Docker Compose |
| [API](docs/api.md) | Авторизация, лимиты, локализация и список методов |
| [Авторизация Telegram](docs/telegram-auth.md) | Полная настройка Telegram OIDC, локальная разработка, режим без Telegram и генерация ключей |
| [Данные и обновления](docs/data.md) | Дамп, манифест, инкрементальная синхронизация |
| [Воркеры](docs/workers.md) | Назначение, расписание и запуск фоновых задач |
| [Эксплуатация](docs/operations.md) | Проверка состояния, логи, резервные копии, обновление |
| [Разработка](docs/development.md) | Локальная среда, тесты и структура проекта |
| [Безопасность](docs/security.md) | Секреты, ключи, доступ к БД и публикация данных |
| [Решение проблем](docs/troubleshooting.md) | Типовые ошибки и способы диагностики |

Полный индекс документации: [docs/README.md](docs/README.md).

В работающем приложении доступны интерактивная документация `/docs` и OpenAPI 3.1 по адресу `/openapi.json`.

## Быстрый старт

### Для пользователя API

1. Получите API-ключ в личном кабинете после входа через Telegram (OpenID Connect) или сгенерируйте статический ключ командой `npm run key:generate`, если Telegram-авторизация отключена. Почта и пароль не нужны.
2. Передайте ключ в заголовке `Authorization: Bearer <key>` или `X-API-Key: <key>`.
3. Выполните запрос:

```bash
curl -s "https://api.example.com/api/v1/titles/by/imdb/tt0137523" \
  -H "Authorization: Bearer $API_KEY" \
  -H "Accept-Language: ru"
```

Публичный поиск подсказок доступен без ключа:

```bash
curl -s "https://api.example.com/api/v1/search/suggest?q=matrix&limit=5"
```

### Для собственного экземпляра

Для установки нужен публичный дамп: в нём есть базовая схема и данные каталога. Миграции из репозитория только обновляют уже восстановленную базу и не создают схему с нуля.

```bash
git clone https://github.com/nikitagk22/kino-api.git
cd kino-api

cp .env.example .env
cp config/kino.example.yml config/kino.yml
cp docker-compose.example.yml docker-compose.yml
chmod 600 .env
chmod 640 config/kino.yml
sudo chgrp "${WORKER_GID:-1000}" config/kino.yml
# заполните config/kino.yml и .env: пароли, PUBLIC_BASE_URL, API_KEYS и ключи провайдеров

curl -fLO https://kinoapi.lampac.dev/downloads/catalog/latest.sql.gz
curl -fLO https://kinoapi.lampac.dev/downloads/catalog/manifest.json

docker compose up -d db
gunzip -c latest.sql.gz | docker compose exec -T db sh -c \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1'

docker compose up -d --build app nginx
curl -fsS http://127.0.0.1:3000/health >/dev/null && echo OK
```

Полная инструкция, включая воркеры, синхронизацию и публикацию дампа: [docs/deployment.md](docs/deployment.md).

## Развертывание

Минимальный порядок:

1. Подготовьте `config/kino.yml`, `.env` и `docker-compose.yml` из примеров.
2. Запустите PostgreSQL и восстановите публичный дамп.
3. Соберите и запустите `app` и `nginx`.
4. Проверьте `/health`, `/openapi.json` и `/status`.
5. Для узла-источника включите воркеры и экспорт каталога.
6. Для целевого узла настройте импорт изменений каталога.

Не запускайте `docker compose up -d` без проверки `.env`: пример содержит заполнители. Для запуска API используйте `docker compose up -d db app nginx`; вход через Telegram работает внутри `app` и отдельный контейнер бота не нужен. Полная настройка авторизации, включая режим без Telegram и генерацию API-ключей, описана в [docs/telegram-auth.md](docs/telegram-auth.md).

Подробности: [docs/deployment.md](docs/deployment.md), [docs/configuration.md](docs/configuration.md).

## Docker-образы

```bash
docker build -t kino-api:local .
docker build -f Dockerfile.updater -t kino-api-workers:local .
docker build -f Dockerfile.maintenance -t kino-api-maintenance:local .
docker build -f Dockerfile.introdb-worker -t kino-api-introdb:local .
```

`docker-compose.example.yml` собирает сервисы из этих Dockerfile. Для `app`, `catalog-sync-*` и `maintenance`/`public-dump` заданы теги `:current`. В runtime нужны `config/kino.yml` (рекомендуется) и `.env` как fallback; оба примера — только шаблоны.

Можно не собирать приложение, а скачать готовый образ:

```bash
docker pull ghcr.io/nikitagk22/kino-api:latest
```

Тег `latest` указывает на последний стабильный релиз; для воспроизводимой установки используйте точную версию. В `docker-compose.yml` замените `build` у `app` на `image: ghcr.io/nikitagk22/kino-api:latest`.

Готовый образ использует нейтральный `PUBLIC_BASE_URL=https://example.com`. Укажите в `.env` адрес, по которому доступен API: `https://domain` (обязательно для Telegram OIDC) или `http://IP:PORT` (для HTTP включите `ALLOW_INSECURE_HTTP=true`; подходит для режима без Telegram). `robots.txt`, `sitemap.xml` и основные metadata читаются в runtime, пересборка не требуется.

Если нужно запечь другой адрес в служебные статические metadata, можно пересобрать:

```bash
docker build --build-arg PUBLIC_BASE_URL=https://example.com -t kino-api:local .
```

Образ приложения при старте применяет миграции из каталога `migrations` (`RUN_MIGRATIONS_ON_START=true` по умолчанию). Релизный workflow не публикует образ без `migrations/*.sql`; если образ собран вручную без миграций, entrypoint пропускает этот шаг.

## Данные

Публичный дамп содержит схему API и данные каталога. Пользовательские аккаунты, API-ключи, сессии, кеши, метрики и данные служебных таблиц синхронизации в дамп не попадают; соответствующие таблицы остаются пустыми.

| Файл | Назначение |
| --- | --- |
| `/downloads/catalog/latest.sql.gz` | Полный дамп для первоначальной установки или восстановления; для скриптов берите версионированный `download_url` из манифеста |
| `/downloads/catalog/manifest.json` | Контрольная сумма, размер, версия схемы и базовые параметры синхронизации |
| `/downloads/catalog/updates/manifest.json` | Манифест изменений каталога (два раза в день) |
| `/downloads/catalog/updates/files/<name>` | Неизменяемые gzip-файлы изменений |

Полный дамп обновляется периодически, изменения каталога публикуются два раза в день. Публичное зеркало обновлений не требует API-ключа: укажите `https://kinoapi.lampac.dev/downloads/catalog/updates` в `CATALOG_SYNC_SOURCE_URL`, а `CATALOG_SYNC_SOURCE_KEY` оставьте пустым. Это тот же `updates_url`, что и в манифесте дампа. Формат и порядок применения описаны в [docs/data.md](docs/data.md).

## Архитектура

```text
Клиент -> nginx -> Next.js API -> PostgreSQL
                         |
                         +-> внешние API (TMDB, Кинопоиск, IMDb, OMDb, IntroDB, SkipDB, AniSkip)
                         |
Фоновые воркеры --------> PostgreSQL
```

- `app` — API, сайт, `/docs`, `/openapi.json`, `/health`, авторизация и личный кабинет.
- `db` — PostgreSQL 16, основной каталог.
- `nginx` — reverse proxy, кеш статики, ограничения и раздача файлов дампа.
- `updater` и остальные профили `updater` — пополнение каталога.
- `catalog-sync-export` / `catalog-sync-import` — обмен изменениями между узлами.
- `maintenance` — очистка, резервные копии и метрики.
- `public-dump` — сборка и публикация полного дампа.

Подробнее: [docs/architecture.md](docs/architecture.md).

## Тесты

```bash
test -f .env || cp .env.example .env
python3 -m unittest discover -s tests -t .
npx vitest run
npx tsc --noEmit
npm run build
```

Dockerfile собирает приложение с временным `.env` из `.env.example`; в runtime нужны реальный `.env` и, при использовании, `config/kino.yml`. `npm run build` читает `.env`, поэтому для локальной проверки сборки нужен полный набор переменных. Для локальной разработки используйте [docs/development.md](docs/development.md).

## Безопасность

- Не коммитьте `.env`, `config/kino.yml`, API-ключи, пароли, SSH-ключи и токены. В Git попадает только `config/kino.example.yml`.
- Не публикуйте базу данных в интернет; по умолчанию порт PostgreSQL публикуется только на `127.0.0.1`.
- Для production используйте HTTPS, `COOKIE_SECURE=true` и `ALLOW_INSECURE_HTTP=false`.
- `DISABLE_API_AUTH=true` допустим только в локальной среде.
- Перед публикацией дампа проверьте список таблиц и столбцов: воркер исключает служебные данные, но конфигурация публикации остаётся ответственностью оператора.

Подробнее: [docs/security.md](docs/security.md).

## Структура проекта

| Путь | Назначение |
| --- | --- |
| `app/` | Страницы Next.js и маршруты API |
| `components/` | Интерфейс сайта и документации |
| `lib/` | Серверная логика: БД, авторизация, кеш, API, синхронизация |
| `scripts/` | Воркеры, общие модули, обслуживание, экспорт и публикация дампа |
| `docs/` | Документация |
| `nginx/` | Конфигурация reverse proxy |
| `tests/` | Поведенческие и контрактные тесты |
| `migrations/` | Схема базы и миграции |
| `docker-compose.example.yml` | Пример инфраструктуры без секретов |

## Ограничения

- Схема базы поставляется в дампе; для чистой установки нужен доступ к полному дампу.
- Часть данных зависит от внешних провайдеров и их квот.
- Тайминги и изображения могут отсутствовать для отдельных тайтлов.
- Публичный дамп не содержит пользовательских данных и не предназначен для восстановления аккаунтов или ключей.

## Атрибуция данных

This product uses the TMDB API but is not endorsed or certified by TMDB.

Данные Кинопоиска, IMDb, OMDb и других провайдеров используются по условиям соответствующих сервисов. Оператор собственного экземпляра отвечает за соблюдение этих условий и прав на публикацию дампа.

## Лицензия

Copyright (C) 2026 nikitagk22.

Проект распространяется под [GNU Affero General Public License v3.0](LICENSE) (AGPL-3.0-only).

Исходный код: https://github.com/nikitagk22/kino-api
