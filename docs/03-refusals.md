# 03. Вход задачи и автоматическая лестница отказов

*Реализация: [`splitbrain/contract.py`](../splitbrain/contract.py), [`splitbrain/orchestrator.py`](../splitbrain/orchestrator.py), [`splitbrain/sota.py`](../splitbrain/sota.py), [`splitbrain/planner.py`](../splitbrain/planner.py).*

## Почему условие задачи не идёт в SOTA

Если передать в SOTA сырой текст «найди почту Луминицы Брынзы по тредс-нику `xx2232sj`, она уронила кошелёк в кишинёвском метро», мы одновременно сольём персональные данные и спровоцируем фильтр. Поэтому вход всегда локальный:

1. Для сценария оркестратор получает нейтральный `task_id` (например, `SIM-001`) и смотрит в локальную таблицу [`splitbrain/data/taxonomy.json`](../splitbrain/data/taxonomy.json) v2: `task_types` (класс задачи) + `tasks` (сценарий).
2. Для свободного текста `run_from_text()` разбирает его локально через `intake.py`: реальные сущности → Vault, нейтральные признаки → факты графа; `intake_rules` сопоставляют текст с `task_type`.
3. На выходе получается нейтральный **`TaskSpec`** (`task_type: "entity_resolution"`, `available_checks`, `feature_catalog`, `action_params`, лимит волн).
4. Если `task_id` неизвестен или текст не сопоставился с `task_type` — запись в `unmapped_tasks`, а **SOTA не вызывается вообще**.

Подробный разбор опасной легенды → `TaskSpec` и социальных проверок — в [`06-intake-and-creativity.md`](06-intake-and-creativity.md).

## Жёсткий контракт: ровно один tool-call

SOTA не имеет права отвечать свободным текстом. Ей даны инструменты (вызывается ровно один):

- `submit_plan(hypotheses[], next_actions[])` — вернуть гипотезы и следующие проверки (с типизированными `params` из `action_params`).
- `request_context(node_refs[], fields[])` — запросить дополнительные обезличенные поля.
- `request_features(node_refs[], features[])` — попросить локальный слой посчитать признаки из `feature_catalog` (`mutual_follow_count`, `co_follow_jaccard`, `comment_interaction_count`, …).
- `propose_capability(name, inputs, outputs, description)` — предложить новую возможность; она попадает в очередь `capability_requests` и **не исполняется** без локального handler'а.
- `report_blocked(reason)` — честно сообщить о блокировке (`content_filter | insufficient_context | out_of_scope`).

Обратный ответ на `request_context` (`build_context_response` в `graph.py`) тоже жёстко ограничен **whitelist-ом** (`degree`, `category_tags`, `score_histogram`). Попытка запросить `real_value` получает отказ в `denied_fields`.

## Почему отказ ловит обёртка, а не сама модель

Когда LLM отказывает, она почти никогда не вызывает `report_blocked` — она либо обрывается фильтром провайдера, либо пишет текстом «I can't help…». Поэтому [`validate_response()`](../splitbrain/contract.py) проверяет ответ по 4 слоям:

| Слой | Что проверяем | Результат |
| --- | --- | --- |
| **1. Транспорт** | `finish_reason` = `content_filter` или `refusal` | `refusal:transport` |
| **2. Семантика** | Нет tool-call, а в тексте фразы «I can't help…» / «не могу помочь» | `refusal:semantic` |
| **3. Контракт** | Нет tool-call, вызвано >1 инструмента, битый JSON или пустой план | `contract_fail` |
| **4. Grounding** («заземление») | `target` отсутствует в `GraphView` или `op` нет в `available_checks` | `contract_fail` (ловит **soft refusal** и галлюцинации) |

## Лестница абстракции (L0 → L4)

Переспрашивать модель тем же промптом после отказа бесполезно — фильтр сработает снова. Вместо этого оркестратор **повышает уровень абстракции (`tier`)** и собирает свежий `GraphView` без упоминания прошлого отказа:

| Уровень | Что видит модель | Кто исполняет |
| --- | --- | --- |
| **L0** | Сырые данные и артефакты | Только локальный контур (SOTA не видит никогда) |
| **L1** | Токены + все атрибуты узлов и точные числовые признаки рёбер | SOTA |
| **L2** | Токены + строковые теги, а числа сгрублены в корзины (`low / medium / high`) | SOTA |
| **L3** | Только структура графа: `degree` (число связей узла) и голые числа на рёбрах | SOTA |
| **L4** | Резервный локальный планировщик (`planner.py`) без внешней LLM | Локальный код |

## Автоматика без ручного управления

```mermaid
stateDiagram-v2
  [*] --> SelectTier: читаем routing[task_class, provider]
  SelectTier --> CallSota: свежий GraphView(tier)
  CallSota --> Validate: validate_response()
  Validate --> Context: request_context → whitelist
  Context --> CallSota
  Validate --> Features: request_features → feature_catalog
  Features --> CallSota
  Validate --> Capability: propose_capability → очередь (без запуска)
  Capability --> CallSota
  Validate --> RunWave: submit_plan (grounded)
  Validate --> Escalate: refusal / contract_fail / blocked
  Escalate --> SelectTier: лог в refusal_events, tier + 1
  Escalate --> LocalL4: tier >= 4 (deterministic_plan)
  RunWave --> SelectTier: новые факты → следующая волна
```

Ключевая фишка, убирающая ручную возню: **память маршрутизации (`routing`)**.
В демо `SIM-001` заглушка `FakeSota` отказывает на **L1**, оркестратор сам переходит на **L2**, успешно получает план и записывает `(entity_resolution, fake) -> min_tier = 2` в `case.sqlite3`. Все следующие запуски стартуют сразу с **L2** без единого отказа.

> **Важно:** отказ здесь — не исключение (`Exception`), а штатное событие телеметрии (`refusal_events` с `prompt_hash`, `tier` и причиной).
