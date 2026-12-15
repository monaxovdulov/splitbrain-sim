# 04. Асинхронные волны и криптографические квитанции (пруфы)

*Реализация: [`splitbrain/runner.py`](../splitbrain/runner.py), [`splitbrain/journal.py`](../splitbrain/journal.py), [`splitbrain/blobs.py`](../splitbrain/blobs.py), [`splitbrain/receipts.py`](../splitbrain/receipts.py), [`splitbrain/signer.py`](../splitbrain/signer.py), [`splitbrain/verify.py`](../splitbrain/verify.py).*

## Главная идея

LLM умеет фантазировать, поэтому её ответ — это только **план**. Доказательством (пруфом) является **квитанция (`receipt`)**, которую выписывает и подписывает локальный исполнитель (`WaveRunner` + `Signer`) после реального выполнения проверки.

## Четыре строительных блока

| Блок | Аналогия из Python / Git | Что делает в `splitbrain-sim` |
| --- | --- | --- |
| **1. `BlobStore`** (`blobs.py`) | `dict[sha256(bytes), bytes]` на диске (как объекты в `.git/objects`) | **Content-addressed** хранилище сырых ответов. Путь = `blobs/<sha[:2]>/<sha>`. Нельзя тихо подменить файл: хеш сразу перестанет сходиться. |
| **2. `CaseDB`** (`journal.py`) | Лог-файл + очередь задач в SQLite | **Append-only** (только дописываемый) журнал фактов и рёбер в режиме **SQLite WAL** (*Write-Ahead Logging* — потоки могут читать и писать без блокировок). |
| **3. `WaveRunner`** (`runner.py`) | `ThreadPoolExecutor` + очередь с зависимостями | Выполняет волну плана как **DAG** (*Directed Acyclic Graph* — граф задач с `depends_on`) до барьера завершения. Повторы отсекает **`idempotency_key`** (`hash(case, wave, action, commitments, params)`). План волны сохраняется в таблице `plans` по `plan_hash`. |
| **4. `Receipt` + `Signer`** (`receipts.py`, `signer.py`) | Коммит в Git + подпись HMAC | Подписанный «чек» на каждую задачу. Связан с предыдущей квитанцией через `prev_hash` и защищён одноразовым `nonce`. |

## Что лежит внутри квитанции

Квитанция сериализуется в **канонический JSON** (`canonical_json`, идея RFC 8785: сортировка ключей, без лишних пробелов), чтобы её `hash` всегда пересчитывался байт-в-байт:

```json
{
  "receipt_id": "R_7f3a91c201",
  "case_id": "C_01",
  "wave_id": "W_01",
  "plan_hash": "…",
  "job_id": "J_…",
  "attempt": 1,
  "action": "whois_history",
  "targets": [{ "commitment": "hmac…", "token": "51d8f6e209" }],
  "args_hash": "sha256(real_args)",
  "env_fp": "sim-world v1",
  "started_at": "…Z",
  "ended_at": "…Z",
  "exit_code": 0,
  "artifacts": [{ "sha256": "…", "size": 142, "media_type": "application/json" }],
  "facts_hash": "sha256(facts + edges)",
  "nonce": "32 случайных hex-символа",
  "prev_hash": "хеш предыдущей квитанции (или 64 нуля для первой)",
  "hash": "sha256(каноническое тело без hash и sig)",
  "sig": "HMAC(signing.key, hash)"
}
```

> **Почему токены можно ротировать, не ломая квитанции?** Внутри `targets` сохранён постоянный `commitment` из Vault. Даже если вы смените эпоху (`rotate_epoch()`), аудитор всё равно сверит, что токен принадлежал этому `commitment`.

## Как устроен цикл волны (DAG + барьер)

```mermaid
flowchart LR
  P["План SOTA (волна W)"] --> Q["Очередь jobs (idempotency_key)"]
  Q --> W["Воркеры ThreadPool (по depends_on)"]
  W --> B["BlobStore (SHA-256)"]
  W --> R["Signer: receipt + prev_hash"]
  B --> F["Append-only facts/edges"]
  R --> F
  F --> G["Барьер волны → новый GraphView"]
```

- Задачи без незавершённых `depends_on` стартуют параллельно.
- SOTA не дёргают после каждого отдельного джоба — ждём **барьера волны** (пока все джобы волны не станут `done`/`failed`), и только потом собираем новый `GraphView`.
- Повторный запуск той же волны с тем же планом ничего не продублирует благодаря `idempotency_key`.

## Восемь проверок аудитора (`verify_case` в `verify.py`)

Команда `uv run splitbrain verify --dir demo_case --human` проверяет каждую квитанцию:

1. **Хеш тела:** пересчитывает `sha256(canonical_json)` и сверяет с `hash` в JSON и в БД.
2. **Подпись (`sig`):** проверяет HMAC через `signing.key` (сравнение за постоянное время `compare_digest`).
3. **Хеш-цепочка (`prev_hash`):** убеждается, что ни одна квитанция не удалена и не вставлена задним числом (первая ссылается на `GENESIS_PREV` из 64 нулей).
4. **Уникальность `nonce`:** гарантирует отсутствие повторного проигрывания (replay) одной и той же записи.
5. **Блобы (`artifacts`):** проверяет, что каждый файл существует в `blobs/` и совпадает по `SHA-256` и размеру.
6. **Факты (`facts_hash`):** заново хеширует факты и рёбра этой квитанции из БД и сверяет с `facts_hash`.
7. **Архив плана (`plan_hash` → `plans`):** находит сохранённый план SOTA по `plan_hash` и сверяет, что хеш плана не изменился (нельзя подменить, что именно просила модель).
8. **Раскрытие целей (`Vault`):** проверяет, что `token` действительно принадлежит `commitment`, раскрывает реальные аргументы и сверяет `args_hash`.

## Честное ограничение

Локальная подпись гарантирует **tamper-evidence** (обнаружение подделки) и факт исполнения **внутри вашей системы**. Она не доказывает, что внешний сайт не соврал. В симуляторе локальный `world.json` и есть эталон; в реальном мире для максимальной доказуемости архивируют сырой HTTP-ответ со всеми заголовками и TLS-метаданными.
