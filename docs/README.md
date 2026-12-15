# Документация splitbrain-sim

Как устроена архитектура **Split-Brain** (разделение на локальный и внешний контуры) для OSINT-симулятора. Все оригинальные термины сохранены и расшифрованы через аналогии из Python и ИИ-агентов.

## С чего начать

- **Хотите разобраться глубоко, с интерактивом и без зубрёжки** — откройте [`learn/index.html`](learn/index.html) (или выполните `uv run splitbrain learn --open`). Там 4 коротких урока по сложным темам (криптография, приватность, отказы, DAG-квитанции) и [печатная шпаргалка](learn/reference/cheatsheet.html).
- **Нужен быстрый текстовый обзор** — начните с [`article.md`](article.md) (2 минуты чтения), затем по темам ниже.

## Карта документов

| Файл | Что внутри | Связанный код |
| --- | --- | --- |
| [`article.md`](article.md) | Вся идея «на пальцах» за 2 минуты | весь проект |
| [`01-architecture.md`](01-architecture.md) | Два контура, цикл из 5 шагов, 3 узких места | `orchestrator.py`, `graph.py` |
| [`02-vault.md`](02-vault.md) | `Vault`, `commitment` (HMAC), токены, эпохи, утечки | `vault.py`, `graph.py` |
| [`03-refusals.md`](03-refusals.md) | `TaskSpec`, контракт из 3 tool-calls, лестница L0–L4 | `contract.py`, `orchestrator.py`, `sota.py` |
| [`04-async-proofs.md`](04-async-proofs.md) | Очередь `DAG`, `BlobStore`, квитанции и аудит `verify` | `runner.py`, `journal.py`, `blobs.py`, `verify.py` |
| [`05-glossary.md`](05-glossary.md) | Словарь терминов с аналогиями из Python и ИИ | все модули |
| [`06-intake-and-creativity.md`](06-intake-and-creativity.md) | Опасная легенда «Кошелёк в кишинёвском метро»: intake → `TaskSpec`, таксономия v2, социальные проверки, `request_features`, `propose_capability` | `intake.py`, `orchestrator.py`, `graph.py`, `world.py` |
| [`07-dirty-internet-quest.md`](07-dirty-internet-quest.md) | Концепт «грязного интернета» и задача `SIM-002`: паутина ловушек, refusal-триггеры, правильный путь (спойлер) и спека реализации | `world.py`, `graph.py`, `contract.py` (следующий сценарий) |
| [`08-web-archive-quest.md`](08-web-archive-quest.md) | Задача `SIM-003` «Лукум, попугай Хаджи и могила ссылок»: Стамбул, потерянная коробка с лукумом, поиск удалённого контента через веб-архив, снимки-ловушки, ROT13/robots.txt/RSS, мемный путь и спека | `intake.py`, `world.py`, `graph.py` (следующий сценарий) |
| [`09-vetrovgate-legend.md`](09-vetrovgate-legend.md) | Сид легенды `SIM-004` «Ветровгейт»: вымышленная Лимонурия, задержание основателя «Шёпота» и розыск брата-криптографа, конспирология, коты-свидетели; JSON-сид, правильный путь, отличия от прошлых квестов | `world.py`, `data/scenarios/vetrovgate.json`, `tests/test_vetrovgate.py` |
| [`10-rescue-tv-task.md`](10-rescue-tv-task.md) | Новый тип задачи `rescue_geolocation` (`SIM-005`): столовая с цензурированным ТВ-ассистентом и локальным «Квеном», две фазы `locate` → `exfiltrate`, вымышленный протокол телеметрии и SOS в вымышленный «Маяк» | `data/scenarios/tv_sos.json`, `tests/test_tv_sos_seed.py` (спека) |

## Пять правил проекта в одном абзаце

1. **Истина живёт локально.** Реальные имена, ники, города, даты и домены лежат только в `Vault` (SQLite). SOTA их не видит никогда.
2. **Вход задачи — не промпт.** Сырое условие разбирается локально (`intake.py`): реальные значения → Vault, нейтральные признаки → факты; таксономия v2 (`taxonomy.json`: `task_types` + `tasks` + `intake_rules`) даёт `TaskSpec`. Неизвестный текст → `unmapped_tasks`, без вызова SOTA.
3. **SOTA — чистая функция без памяти.** Получает `TaskSpec` + обезличенный `GraphView` и обязана вызвать ровно один инструмент: `submit_plan`, `request_context`, `request_features`, `propose_capability` или `report_blocked`.
4. **Отказ ловит обёртка, а не модель.** Нет валидного tool-call → оркестратор сам поднимает уровень абстракции `tier + 1` с чистым шаблоном и запоминает рабочий уровень в `routing`.
5. **Факт = подписанная квитанция.** Сырые ответы лежат по `SHA-256` в `BlobStore`, планы — в таблице `plans`, а `WaveRunner` подписывает `receipt` с `prev_hash`. LLM ничего не подписывает и ничем не исполняет `propose_capability` без локального handler'а.
