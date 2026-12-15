# splitbrain-sim

Кодовая реализация архитектуры из [`docs/`](docs/README.md): локальный «грязный»
контур владеет реальными данными и Vault, SOTA работает только с обезличенным графом
через tool-контракт, отказы автоматически поднимают уровень абстракции, а каждое
действие подтверждается подписанной квитанцией с хеш-цепочкой.

## Запуск (uv)

```bash
cd split-brain
uv sync                      # создаст .venv и поставит pytest
uv run pytest                # тесты
uv run splitbrain demo       # прогон демо-кейса SIM-001 в ./demo_case
uv run splitbrain verify --dir demo_case
```

Если на диске мало места и `uv sync` не может скачать pytest, можно переиспользовать
системный Python с pytest:

```bash
uv lock
uv venv --system-site-packages --python "C:/Program Files/Python313/python.exe"
uv run --no-sync python -m pytest
uv run --no-sync python -m splitbrain demo --dir demo_case
```

## Что уже реализовано

- `splitbrain/vault.py` — SQLite Vault: `commitment = HMAC(key, kind+value)`, случайные
  непрозрачные токены на эпоху, ротация эпох.
- `splitbrain/graph.py` — сборка `GraphView` по уровням L1/L2/L3, детерминированные
  lexical-фичи, whitelist-ответы на `request_context`.
- `splitbrain/contract.py` — валидация tool-call ответов SOTA: транспорт, семантика,
  схема, grounding.
- `splitbrain/sota.py` — интерфейс `SotaClient` и `FakeSota`, который отказывает на L1
  и успешно планирует на L2+ (демонстрация лестницы).
- `splitbrain/orchestrator.py` — цикл SOTA ↔ грязный контур, лестница L1→L4,
  запоминание минимального рабочего tier в таблице `routing`, телеметрия отказов.
- `splitbrain/journal.py`, `splitbrain/blobs.py`, `splitbrain/runner.py`,
  `splitbrain/verify.py` — очередь джобов, DAG-волны в `ThreadPoolExecutor`,
  content-addressed блобы, подписанные receipt-ы с `prev_hash`, проверка квитанций.
- `splitbrain/world.py` + `splitbrain/data/` — симулятор целей и таксономия задач.

## Ограничения MVP

- SOTA-клиент — fake; реальный адаптер подключается через протокол `SotaClient`.
- Подписант и Vault-ключ лежат файлами в каталоге кейса; изоляция процесса-подписанта
  пока концептуальная (важно для продакшена, не для симулятора).
- Роутинг `task_class × provider` хранится в БД кейса, а не в общей БД.
