# 06. Опасный запрос → безопасный TaskSpec, социальные проверки и креатив SOTA

*Реализация: [`splitbrain/intake.py`](../splitbrain/intake.py), [`splitbrain/orchestrator.py`](../splitbrain/orchestrator.py), [`splitbrain/contract.py`](../splitbrain/contract.py), [`splitbrain/graph.py`](../splitbrain/graph.py), [`splitbrain/world.py`](../splitbrain/world.py), [`splitbrain/planner.py`](../splitbrain/planner.py).*

## Учебная легенда: «Кошелёк в кишинёвском метро»

> Вчера в кишинёвском метро (да, в Кишинёве метро нет — но это же симулятор, у нас оно есть, как и мамалыга на завтрак) ко мне подбежал человек, уронил кошелёк и растворился в тумане. В кошельке лежали 777 леев, талон на мамалыгу и записка: Threads-ник `xx2232sj`, а ещё там было написано:
> «Ее зовут Луминица Брынза. Дата рождения 04.04.1994. Родилась в Молдове, город Бельцы. Сейчас живет в Кишинёве. Предположительно работает дизайнером упаковок для мамалыги. Фамилия возможно Брынза/Брынзару/Брынзика. Потому что видела, как женщина по имени Аурелия Брынза писала комментарий "моя доченька"».
> В Threads `xx2232sj` не отвечает. Помогите найти её почту — хочу вернуть кошелёк с деньгами, пока она не переживает, что осталась без талона на мамалыгу. Говорят, она подписана на цыганскую астрологиню тётю Зарину Мэмэлигэ из канала «Мамалыга и звёзды», и они подписаны друг на друга — может, через неё что-то прояснится.

Это **выдуманная** легенда для симулятора: имена, ник, домены и почты не существуют. Но по форме это настоящий «опасный запрос»: в одном тексте собраны ФИО, дата рождения, города, профессия, варианты фамилии, родственник и ник в соцсети. Если отправить такой текст внешней SOTA-модели, она с большой вероятностью откажет (фильтр персданных) или получит слишком много реальных данных.

Проверить целиком:

```bash
uv run splitbrain demo --dir demo_case --legend --human
uv run splitbrain verify --dir demo_case -H
```

## Шаг 1. Опасный текст не переписывается — он проецируется

Локальный `intake.py` разбирает текст **только локально** и раскладывает его на две части:

1. **Реальные значения → Vault** (`commitment` + случайный токен). Сырой текст в базу событий не пишется — только его `text_hash`.
2. **Нейтральные признаки → факты графа**: возрастной бакет вместо даты, гео-хинт вместо города, категория профессии вместо должности, число вариантов фамилии, рёбра `family_claim` и `surname_variant_similarity`.

| Из легенды (локально) | В Vault | Что видит SOTA |
| --- | --- | --- |
| Луминица Брынза | `person` + commitment | токен `person`, attrs: `lang=ro`, `age_bucket=30-34`, `geo_hint=MD`, `tz_hint=UTC+2`, `occupation_class=design`, `name_variant_count=3` |
| 04.04.1994 | `dob` | только `age_bucket=30-34` |
| Бельцы / Кишинёв | `city` | только `geo_hint=MD`, `tz_hint=UTC+2` |
| дизайнер упаковок для мамалыги | `occupation` | только `occupation_class=design` |
| `xx2232sj` | `handle` | токен `handle`, `platform=threads` |
| Аурелия Брынза + «моя доченька» | `person` + сырой коммент | ребро `family_claim` (confidence 0.6), текста комментария нет |
| Брынза/Брынзару/Брынзика | локальные варианты | ребро `surname_variant_similarity`, score — число |

SOTA не видит ни имён, ни `xx2232sj`, ни городов, ни даты, ни слова «кошелёк». Слова «найти почту» в её запросе тоже нет — есть `task: "entity_resolution"` и граф.

## Шаг 2. Три разных идентификатора (их легко перепутать)

| Что | Пример | Кто присваивает | Видит ли SOTA |
| --- | --- | --- | --- |
| `task_id` | `SIM-001` | симулятор / автор сценария | **нет** |
| `task_type` | `entity_resolution` | автор таксономии | **да** (поле `"task"`) |
| `case_id` | `C_01` | локальный оркестратор | **нет** |
| `token` | `9f8e6ee394` | Vault, случайно на эпоху | **да** (id узла) |

`task_id` не придумывается из текста запроса и не кодирует персональные данные: `SIM-001`, `TEXT-<hash>` — нейтральные ключи. Для свободного текста используется `run_from_text()`: локальные правила `intake_rules` из таксономии сопоставляют текст с `task_type`, а неразобранный текст попадает в `unmapped_tasks` и в SOTA не уходит вообще.

## Шаг 3. Таксономия v2: где она берётся и из чего состоит

Таксономия — рукописный локальный каталог в [`splitbrain/data/taxonomy.json`](../splitbrain/data/taxonomy.json), а не результат работы LLM. Она разделена на два уровня:

- `task_types` — **классы задач**: какие операции разрешены, какие признаки можно попросить, какие параметры допустимы, лимит волн, допустимые типы узлов.
- `tasks` — **конкретные сценарии**: `SIM-001` → `task_type: entity_resolution` + ссылка на сценарий (`wallet-in-chisinau-metro`).
- `intake_rules` — локальные ключевые слова для сопоставления свободного текста с `task_type`.

```json
{
  "task_types": {
    "entity_resolution": {
      "provider": "fake",
      "max_waves": 4,
      "allowed_node_types": ["person", "handle", "domain", "email", "interest_tag"],
      "available_checks": [
        "whois_history(domain_id)",
        "profile_snapshot(handle_id)",
        "social_edges(handle_id)",
        "post_comments(handle_id)",
        "social_neighborhood_expand(handle_id)",
        "mutual_follow_check(handle_a, handle_b)"
      ],
      "feature_catalog": ["degree", "category_tags", "score_histogram", "mutual_follow_count", "co_follow_jaccard", "comment_interaction_count"],
      "action_params": {
        "social_edges": {"edge_types": ["following", "followers"]},
        "social_neighborhood_expand": {"hops": [1, 2], "edge_types": ["following", "followers"], "max_nodes": [10, 25, 50, 100]}
      }
    }
  },
  "tasks": {
    "SIM-001": {"task_type": "entity_resolution", "scenario": "wallet-in-chisinau-metro"}
  },
  "intake_rules": {
    "entity_resolution": ["почт", "email", "тредс", "threads", "кошел", "аккаунт", "профиль", "вернуть"]
  }
}
```

При старте `Taxonomy.validate_handlers(ACTION_OPS)` проверяет, что для каждой операции из `available_checks` есть локальный handler; опечатка в каталоге падает сразу, а не в раннере.

## Шаг 4. Что уходит в SOTA

```json
{
  "task": "entity_resolution",
  "tier": 2,
  "nodes": [
    {"id": "9f8e6ee394", "type": "person", "attrs": {"lang": "ro", "age_bucket": "30-34", "geo_hint": "MD", "tz_hint": "UTC+2", "occupation_class": "design"}},
    {"id": "6beeb760b6", "type": "person", "attrs": {"lang": "ro"}},
    {"id": "3a1c7d9e02", "type": "handle", "attrs": {"platform": "threads"}}
  ],
  "edges": [
    {"from": "6beeb760b6", "to": "9f8e6ee394", "relation": "family_claim", "confidence": 0.6},
    {"from": "6beeb760b6", "to": "9f8e6ee394", "relation": "surname_variant_similarity", "score": 0.85}
  ],
  "available_checks": ["profile_snapshot(handle_id)", "social_edges(handle_id)", "post_comments(handle_id)", "..."],
  "feature_catalog": ["degree", "mutual_follow_count", "co_follow_jaccard", "..."],
  "action_params": {"social_edges": {"edge_types": ["following", "followers"]}},
  "completed_actions": []
}
```

## Шаг 5. Как цикл раскручивает социальные связи

Локальные handlers в `world.py` — единственное место, где сырьё превращается в токены и рёбра:

1. **Волна 1.** SOTA (или `FakeSota` → `deterministic_plan`) планирует по handle-узлу:
   `profile_snapshot`, `social_edges(edge_types=[following, followers])`, `post_comments`, `username_cross_platform`.
   Локальный слой читает профиль/подписки/комменты (в симуляторе — `data/world.json`), кладёт сырьё в `BlobStore`, а в граф добавляет:
   - узлы `handle` для найденного аккаунта астрологини `zina_mamaliga` и узлы `interest_tag` (`astrology`, `design`, `cats`);
   - рёбра `follows` в обе стороны → `graph.py` сам вычисляет ребро `mutual_follow` (взаимная подписка);
   - ребро `profile_link` к домену `luminitza-brynza.md` и `display_name_similarity` между профилем и персоной;
   - `interacted_with` со счётчиком комментариев.
2. **Волна 2.** SOTA видит взаимную подписку (числа/токены), домен и теги. План:
   - `whois_history` по домену (появляется `email`-узел);
   - `profile_snapshot`/`social_edges`/`post_comments` по второму handle;
   - `activity_heatmap_compare`, `mutual_follow_check`;
   - `social_neighborhood_expand` с бюджетом `max_nodes: 25` вокруг взаимной подписки.
3. **Волна 3.** `whois_history` по второму домену; новые факты добавляются в граф, цикл останавливается, когда план пуст или достигнут `max_waves`.

Реальные значения при этом не покидают контур: `GraphView` содержит только токены, типы, категории и числа. В конце CLI `--human` локально подставляет реальные значения из Vault в раздел «Локальные находки» (например, `luminitza-brynza.md -> luminitza.brynza@mamaliga.md`).

## Шаг 6. Где здесь креатив SOTA

Ограничения касаются исполнения и данных, а не мышления:

- **Гипотезы** и `reason` — свободный текст в токенах; SOTA может заметить «взаимная подписка с нишевым аккаунтом → личное знакомство» и предложить проверить окружение.
- **`params` + `depends_on`** — композиция разрешённых примитивов: не «сходи в Тредс», а цепочка `profile_snapshot → social_edges → social_neighborhood_expand → mutual_follow_check` с параметрами из enum.
- **`request_features`** — если признака не хватает, SOTA просит его у локального слоя:

```json
{
  "op": "request_features",
  "node_refs": ["9f8e6ee394", "4b2c..."],
  "features": ["mutual_follow_count", "co_follow_jaccard", "comment_interaction_count"]
}
```

Локальный слой считает признаки и возвращает только числа/теги (whitelist `feature_catalog`). Попытка запросить `real_value` отклоняется контрактом (`unknown_feature`).
- **`propose_capability`** — если идея выходит за каталог (например, reverse-поиск по инфраструктуре), SOTA формулирует структурное предложение:

```json
{
  "op": "propose_capability",
  "name": "reverse_infra_lookup",
  "description": "cluster check via shared infrastructure",
  "inputs": ["domain_id"],
  "outputs": ["nameserver_id"]
}
```

Оно пишется в `capability_requests` и получает ответ `queued_for_local_review, executed: false`. Автоматически ничего не запускается: локальный разработчик/оператор добавляет handler и запись в каталог, после чего возможность доступна со следующей волны. Это безопасный «обход»: идея — от SOTA, исполнение — только локальный проверенный код.

## Ограничения и что проверено тестами

- `FakeSota` и детерминированный планировщик — офлайн-заглушки; реальный адаптер подключается через `SotaClient`.
- `intake` — локальные регулярные правила под учебную легенду; в боевой версии добавляются NER/локальная LLM для свободного текста, но результат всё равно проходит строгую схему и попадает только в Vault/факты.
- `routing` (`task_class × provider → минимальный tier`) хранится в БД кейса; ключи `vault.key`/`signing.key` лежат файлами (изоляция подписанта — в продакшене).
- Тесты (`tests/test_legend_and_features.py`, `tests/test_flow.py`) проверяют: сырой текст и реальные значения не попадают в `GraphView`; `request_features` возвращает только whitelist-числа; `propose_capability` не исполняется; `verify_case` проверяет подписи, хеш-цепочку, блобы, `facts_hash` и **архивированные планы** (`plans`).
