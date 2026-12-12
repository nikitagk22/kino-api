"""Автоматическая загрузка config/kino.yml для Python-процессов.

Python импортирует ``sitecustomize`` при старте, если каталог со скриптами
находится в ``PYTHONPATH``. Образы воркеров уже выставляют
``PYTHONPATH=/app/scripts``, поэтому отдельный импорт в каждом скрипте не нужен.

Отключить автозагрузку можно через ``KINO_CONFIG_DISABLE=1`` (так делает
worker_gate, чтобы не читать файл дважды).
"""

from __future__ import annotations

import os
import sys


def _load() -> None:
    if os.environ.get("KINO_CONFIG_DISABLE") == "1":
        return
    try:
        from kino_config import load_into_env

        load_into_env()
    except Exception as error:  # noqa: BLE001 - sitecustomize не должен ломать Python
        print(f"[kino-config] {error}", file=sys.stderr)


_load()
