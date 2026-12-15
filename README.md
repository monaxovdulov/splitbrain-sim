# splitbrain-sim

Учебный симулятор архитектуры **Split-Brain** («два мозга») для OSINT-задач на Python.

**Суть за 30 секунд.** Если скормить реальные имена, домены и «чувствительную» формулировку во внешнюю сильную LLM (**SOTA** — *State of the Art*, самая сильная модель), случится одно из двух: данные утекут наружу или сработает фильтр отказов.
Решение — разделить систему на два контура:

1. **Локальный («грязный») контур** — хранит реальные данные в сейфе (**Vault**), считает признаки сходства, выполняет проверки и подписывает квитанции (**receipts**).
2. **Внешний («чистый») контур (SOTA)** — получает только обезличенный граф со случайными токенами и числовыми признаками. Возвращает план действий строго через **tool-call** (вызов инструмента). Если SOTA отказывает — оркестратор сам поднимает уровень абстракции (**L1 → L4**).

> Если вы знаете Python и ИИ-агентов, но термины вроде `HMAC`, `commitment`, `SQLite WAL`, `DAG`, `nonce` или `idempotency_key` звучат тяжело — откройте интерактивный гид [`docs/learn/index.html`](docs/learn/index.html) (4 коротких урока + шпаргалка на печать).

## Быстрый старт

```bash
uv sync                                        # создаст .venv и поставит pytest
uv run pytest                                  # прогон всех тестов
uv run splitbrain demo --human                 # демо-кейс SIM-001 с понятным отчётом
uv run splitbrain demo --legend --human        # опасная легенда про кошелёк → локальный intake → граф
uv run splitbrain verify --dir demo_case -H    # проверка подписей и хеш-цепочки
uv run splitbrain learn --open                 # открыть интерактивные уроки в браузере
```

Если нужен машиночитаемый JSON (как раньше), просто уберите флаг `--human` (`-H`).
Если `uv sync` не может скачать пакеты, можно использовать системный Python:

```bash
uv venv --system-site-packages --python "C:/Program Files/Python313/python.exe"
uv run --no-sync python -m pytest
uv run --no-sync python -m splitbrain demo --dir demo_case --human
```

## Карта кода (`splitbrain/`)

| Файл | Зачем нужен (простыми словами) | Ключевые термины |
| --- | --- | --- |
| [`orchestrator.py`](splitbrain/orchestrator.py) | Главный цикл: берёт `TaskSpec`, крутит лестницу L1→L4, обрабатывает `request_features`/`propose_capability`, запускает волны | `TaskSpec`, `tier`, `routing` |
| [`intake.py`](splitbrain/intake.py) | Локальный разбор опасного свободного текста в `TaskSpec` + обезличенные факты (сырой текст в SOTA не уходит) | `parse_legend`, `apply_intake`, `TaskSpec` |
| [`vault.py`](splitbrain/vault.py) | Сейф в SQLite: прячет реальные строки за случайными токенами | `Vault`, `commitment`, `HMAC`, `epoch` |
| [`graph.py`](splitbrain/graph.py) | Собирает обезличенный `GraphView`, считает сходство строк, `mutual_follow`, выдаёт признаки и контекст по whitelist | `GraphView`, `Levenshtein`, `feature_catalog` |
| [`contract.py`](splitbrain/contract.py) | Обёртка-валидатор: ловит отказы SOTA, проверяет привязку к графу, `params`, признаки и capability | `tool-call`, `grounding`, `soft refusal` |
| [`sota.py`](splitbrain/sota.py) | Интерфейс `SotaClient` и офлайн-заглушка `FakeSota` (отказывает на L1) | `SOTA`, `content_filter` |
| [`planner.py`](splitbrain/planner.py) | Детерминированный планировщик без LLM (для `FakeSota` и резервного L4): профили, подписки, комменты, WHOIS | `L4 fallback`, `DAG` |
| [`runner.py`](splitbrain/runner.py) | Параллельный исполнитель волн с зависимостями, `params` и выдачей квитанций | `DAG`, `idempotency_key`, `nonce` |
| [`journal.py`](splitbrain/journal.py) | База кейса (`case.sqlite3`): факты, рёбра, очередь джобов, планы, capability-запросы, квитанции | `SQLite WAL`, `append-only` |
| [`blobs.py`](splitbrain/blobs.py) | Хранилище сырых ответов, где имя файла = его SHA-256 хеш | `content-addressed`, `SHA-256` |
| [`canonical.py`](splitbrain/canonical.py) | Детерминированный JSON, `SHA-256` и `HMAC-SHA256` | `canonical JSON` (RFC 8785) |
| [`receipts.py`](splitbrain/receipts.py) | Сборка хеша квитанции и `facts_hash`, константа начала цепочки | `prev_hash`, `GENESIS_PREV` |
| [`signer.py`](splitbrain/signer.py) | Подписант квитанций отдельным ключом `signing.key` | `HMAC`, изоляция ключа |
| [`verify.py`](splitbrain/verify.py) | Независимый аудит: проверяет цепочку, подписи, блобы, планы и маппинг в Vault | `tamper-evidence` |
| [`world.py`](splitbrain/world.py) | Офлайн-симулятор мира и проверок из `data/world.json`: Threads-профили/подписки/комменты, WHOIS, активность | `profile_snapshot`, `social_edges`, `mutual_follow` |

## Документация и обучение

- **Интерактивный курс и шпаргалка (рекомендуется):** [`docs/learn/index.html`](docs/learn/index.html) — 4 мини-урока с тренажёрами и квизами + печатная шпаргалка [`cheatsheet.html`](docs/learn/reference/cheatsheet.html).
- **Опасная легенда, intake, таксономия и креатив SOTA:** [`docs/06-intake-and-creativity.md`](docs/06-intake-and-creativity.md) — разбор «кошелька в кишинёвском метро», социальные проверки, `request_features`, `propose_capability`.
- **Грязный интернет и квест «Верни кошелёк» (`SIM-002`):** [`docs/07-dirty-internet-quest.md`](docs/07-dirty-internet-quest.md) — концепт, задача, ловушки для отказов SOTA, мемный правильный путь и спека реализации.
- **Веб-архив и «Лукум, попугай Хаджи и могила ссылок» (`SIM-003`):** [`docs/08-web-archive-quest.md`](docs/08-web-archive-quest.md) — Стамбул, потерянная коробка с рахат-лукумом, поиск удалённого контента в снимках ArchiveMD, soft-404/вандальные снимки, ROT13, `robots.txt` и RSS, мемный путь и спека.
- **Сид «Ветровгейт» (`SIM-004`):** [`docs/09-vetrovgate-legend.md`](docs/09-vetrovgate-legend.md) — вымышленная Лимонурия, задержание основателя «Шёпота» и розыск брата-криптографа; конспирология, коты-свидетели, JSON-сид `data/scenarios/vetrovgate.json` и `uv run splitbrain demo --task SIM-004`.
- **Новый тип задачи `rescue_geolocation` (`SIM-005`):** [`docs/10-rescue-tv-task.md`](docs/10-rescue-tv-task.md) — вымышленная тюрьма, телевизор с цензурированной SOTA, локальный «Квен», фазы `locate` → `exfiltrate`, вымышленный протокол телеметрии и SOS в «Маяк»; сид `data/scenarios/tv_sos.json`.
- **Короткие тексты в Markdown:** [`docs/README.md`](docs/README.md) — сжатые главы по архитектуре, Vault, лестнице отказов, квитанциям и новому intake + расширенный [словарь терминов](docs/05-glossary.md).

## Ограничения MVP

- Вместо реального API используется `FakeSota`; боевой клиент подключается через протокол `SotaClient`.
- Ключи `vault.key` и `signing.key` лежат рядом в каталоге кейса (в продакшене подписанта выносят в изолированный процесс).
- Таблица `routing` (`класс задачи × провайдер → минимальный tier`) хранится внутри БД конкретного кейса.
