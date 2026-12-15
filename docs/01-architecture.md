# 01. Архитектура: два контура и граница между ними

## Два контура

| | Локальный («грязный») контур | Внешний («чистый») контур — SOTA |
| --- | --- | --- |
| Где работает | Ваша машина / изолированный sandbox | Внешний API сильной LLM |
| Что видит | Реальные имена, домены, сырые ответы, дампы | Только случайные токены, граф и числовые/категориальные признаки |
| Что делает | Сбор данных, расчёт фич, выполнение проверок | Ищет кластеры, строит гипотезы и план следующих шагов |
| Чем владеет | `Vault` (SQLite), `BlobStore`, журнал фактов, ключи | Ничем — **stateless** (без памяти между вызовами) |
| Что подписывает | Квитанции (`receipt`) — через `Signer`, не LLM | Ничего |

> **Главное правило границы:** наружу уходит только обезличенный `GraphView` и список разрешённых операций `available_checks`. Сырой текст, HTML и формулировка задачи границу не пересекают никогда.

## Что видит и что возвращает SOTA

Вход (`GraphView`, собирает [`splitbrain/graph.py`](../splitbrain/graph.py)):

```json
{
  "task": "entity_resolution",
  "tier": 1,
  "nodes": [
    { "id": "9f8e6ee394", "type": "person", "attrs": { "lang": "ro", "age_bucket": "30-34", "geo_hint": "MD" } },
    { "id": "3a1c7d9e02", "type": "handle", "attrs": { "platform": "threads" } },
    { "id": "5d2f8a1c77", "type": "domain", "attrs": {} }
  ],
  "edges": [
    { "from": "6beeb760b6", "to": "9f8e6ee394", "relation": "family_claim", "confidence": 0.6 },
    { "from": "3a1c7d9e02", "to": "5d2f8a1c77", "relation": "profile_link", "source": "profile" }
  ],
  "available_checks": ["profile_snapshot(handle_id)", "social_edges(handle_id)", "whois_history(domain_id)"],
  "feature_catalog": ["degree", "mutual_follow_count", "co_follow_jaccard"],
  "action_params": {"social_edges": {"edge_types": ["following", "followers"]}}
}
```

Выход (аргументы tool-call `submit_plan`, проверяет [`splitbrain/contract.py`](../splitbrain/contract.py)):

```json
{
  "hypotheses": ["2b91e0d411 и 7f3a91c2ab могут быть связаны; ключ к проверке — 51d8f6e209."],
  "next_actions": [
    { "op": "whois_history", "target": "51d8f6e209", "reason": "Проверить регистранта домена" }
  ]
}
```

## Цикл из пяти шагов

```mermaid
flowchart TD
  A["task_id (локально)"] --> B["Taxonomy → TaskSpec"]
  B --> C["Vault: реальные значения → токены"]
  C --> D["GraphView (уровень L1..L3)"]
  D --> E["SOTA: plan(TaskSpec, GraphView)"]
  E --> F{"Валидный tool-call?"}
  F -- "submit_plan" --> G["Де-токенизация через Vault"]
  F -- "request_context" --> H["Whitelist-фичи → обратно в SOTA"]
  H --> E
  F -- "отказ / невалидно" --> I["tier + 1, чистый шаблон"]
  I --> D
  G --> J["WaveRunner: проверки в локальном контуре"]
  J --> K["BlobStore (SHA-256) + подписанный receipt"]
  K --> D
```

1. **Приём задачи (`intake.py`, `orchestrator.py`).** Сырой текст («найди почту Луминицы Брынзы из кошелька в кишинёвском метро») разбирается локально: реальные сущности → Vault, нейтральные признаки → факты. Таксономия v2 (`taxonomy.json`: `task_types` + `tasks` + `intake_rules`) даёт нейтральный `TaskSpec`; неизвестный текст уходит в `unmapped_tasks`.
2. **Токенизация (`vault.py`).** Чистый Python + SQLite (без LLM!) выдаёт каждой сущности случайный токен.
3. **Скрытые фичи (`graph.py`, `world.py`).** До отправки в SOTA Python заранее считает признаки: `lexical_similarity`, `mutual_follow`, счётчики комментариев, теги интересов. Сырые био и комменты сжимаются в категории локально.
4. **План от SOTA (`sota.py`, `contract.py`).** Модель анализирует граф и возвращает `submit_plan` в токенах, может запросить `request_context` / `request_features` и предложить `propose_capability`. При отказе оркестратор автоматически поднимает уровень абстракции (**L1 → L4**).
5. **Исполнение и пруф (`runner.py`, `verify.py`).** Оркестратор подставляет реальные значения из Vault, выполняет волну проверок (включая `profile_snapshot`, `social_edges`, `whois_history`, `social_neighborhood_expand`), сохраняет сырые артефакты по `SHA-256` и подписывает квитанции. Планы архивируются (`plans`), новые факты попадают в граф — цикл повторяется.

## Три места, где такие системы обычно ломаются

| Проблема | Почему возникает | Как закрыто в `splitbrain-sim` |
| --- | --- | --- |
| **Потеря сигнала** | После замены `xx2232sj` и `Луминица Брынза` на случайные ID модель не видит сходства строк и социальных связей. | Локальный код считает `lexical_similarity`, `mutual_follow`, `display_name_similarity` и передаёт их числами/рёбрами (`graph.py`, `world.py`). |
| **Квазиидентификаторы** (*quasi-identifiers*) | Имя скрыли, но в тексте осталось «директор завода в городе X на конференции Y» — по сумме деталей человека легко узнать, и фильтр рубит запрос. | Сырые биографии и посты не уходят вообще — только грубые теги вроде `role: executive`, `industry: manufacturing`. |
| **Триггер на слова** | Слова вроде `dox`, `leak`, `victim` включают фильтр провайдера даже при наличии токенов. | Словарь на стороне SOTA нормализован под нейтральный графовый анализ: `node`, `edge`, `entity_resolution`. |

## Пять инвариантов границы

1. SOTA никогда не видит сырой текст, HTML и реальные значения.
2. Каждый вызов SOTA строится с чистого шаблона (без истории прошлых отказов).
3. Де-токенизацию делает только детерминированный код через `Vault`.
4. SOTA может планировать только операции из локального списка `available_checks`.
5. Ответ SOTA — это **гипотеза/план**, а не факт. Фактом становится только запись с подписанной квитанцией (`04-async-proofs.md`).
