# Конфигурация

`config/kino.example.yml` — публичный пример. Скопируйте его в
`config/kino.yml` и заполните значения:

```bash
cp config/kino.example.yml config/kino.yml
chmod 640 config/kino.yml
sudo chgrp "${WORKER_GID:-1000}" config/kino.yml
```

`config/kino.yml` не коммитится и исключён из Docker-контекста. В Git
попадает только `kino.example.yml`.

Файл читают API, Python-воркеры, maintenance и public-dump.
Значения из YAML имеют приоритет над `.env`; если ключа в YAML нет,
используется переменная окружения, затем `config/defaults.env`. Поэтому
`.env` можно оставить для постепенной миграции и для `POSTGRES_*` при
создании тома базы.

`config/defaults.env` — безопасные значения для отсутствующих ключей. Он не
содержит секретов; пароли и токены задаются в `config/kino.yml` или `.env`.
При наличии `config/kino.yml` воркеры работают только из списка `workers`;
отсутствующий блок выключен.

Проверка:

```bash
python3 -m pip install pyyaml
python3 scripts/kino_config.py --check
```

Подробности и матрица «что требует пересоздания» — в
[docs/configuration.md](../docs/configuration.md),
[docs/operations.md](../docs/operations.md) и
[docs/telegram-auth.md](../docs/telegram-auth.md) (настройка входа через Telegram
и режима со статическим API-ключом).
