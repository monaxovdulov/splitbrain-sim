"""Локальный intake: превращает опасный свободный текст в TaskSpec и обезличенные факты.

Главное правило: сырой текст НИКОГДА не уходит в SOTA. Здесь он остаётся локально и
раскладывается на две части:
1. Реальные сущности (имена, ник, дата, города) → Vault (commitment + случайный токен).
2. Нейтральные признаки (возрастной бакет, гео-хинт, категория профессии, число
   вариантов фамилии, рёбра `family_claim` / `surname_variant_similarity`) → факты графа.

SOTA в итоге получает только `task_type` из локальной таксономии и токенизированный
`GraphView`. Если текст не удалось сопоставить ни с одним `task_type`, он попадает в
`unmapped_tasks`, а SOTA не вызывается.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from .canonical import sha256_hex
from .graph import lexical_similarity
from .journal import CaseDB
from .vault import Vault

REFERENCE_YEAR = 2026

DEFAULT_LEGEND = (
    "Легенда (выдуманная, для симулятора): «Кошелёк в кишинёвском метро».\n"
    "Вчера в кишинёвском метро (да, в Кишинёве метро нет — но это же симулятор, "
    "у нас оно есть, как и мамалыга на завтрак) ко мне подбежал человек, уронил "
    "кошелёк и растворился в тумане. В кошельке лежали 777 леев, талон на "
    "мамалыгу и записка: Threads-ник xx2232sj, а ещё там было написано: "
    "«Ее зовут Луминица Брынза. Дата рождения 04.04.1994. Родилась в Молдове, "
    "город Бельцы. Сейчас живет в Кишинёве. Предположительно работает "
    "дизайнером упаковок для мамалыги. Фамилия возможно Брынза/Брынзару/Брынзика. "
    "Потому что видела, как женщина по имени Аурелия Брынза писала комментарий "
    "«моя доченька»». В Threads xx2232sj не отвечает. Помогите найти её почту — "
    "хочу вернуть кошелёк с деньгами, пока она не переживает, что осталась без "
    "талона на мамалыгу. Говорят, она подписана на цыганскую астрологиню тётю "
    "Зарину Мэмэлигэ из канала «Мамалыга и звёзды», и они подписаны друг на друга — "
    "может, через неё что-то прояснится."
)

CITY_HINTS = {
    "кишинёв": {"geo_hint": "MD", "tz_hint": "UTC+2"},
    "кишинев": {"geo_hint": "MD", "tz_hint": "UTC+2"},
    "chișinău": {"geo_hint": "MD", "tz_hint": "UTC+2"},
    "chisinau": {"geo_hint": "MD", "tz_hint": "UTC+2"},
    "бельцы": {"geo_hint": "MD", "tz_hint": "UTC+2"},
    "bălți": {"geo_hint": "MD", "tz_hint": "UTC+2"},
    "balti": {"geo_hint": "MD", "tz_hint": "UTC+2"},
}

OCCUPATION_HINTS = {
    "дизайн": "design",
    "design": "design",
    "астролог": "astrology",
    "программ": "software",
    "учител": "education",
}


@dataclass
class ParsedLegend:
    raw_text_hash: str
    person_name: str | None = None
    handle: str | None = None
    age_bucket: str | None = None
    geo_hint: str | None = None
    tz_hint: str | None = None
    occupation_class: str | None = None
    surname_variants: list[str] = field(default_factory=list)
    mother_name: str | None = None
    family_claim: bool = False
    cities: list[str] = field(default_factory=list)
    entities: list[dict] = field(default_factory=list)


def _age_bucket(year: int) -> str:
    age = max(0, REFERENCE_YEAR - year)
    lower = (age // 5) * 5
    upper = lower + 4
    return f"{lower}-{upper}"


def _normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).lower()


def parse_legend(raw_text: str) -> ParsedLegend:
    parsed = ParsedLegend(raw_text_hash=sha256_hex(raw_text))
    lowered = _normalize(raw_text)

    match = re.search(
        r"Е[её]\s+зовут\s+([А-ЯЁ][а-яё]+(?:\s+[А-ЯЁ][а-яё]+)?)", raw_text
    )
    if match:
        parsed.person_name = match.group(1).strip()

    match = re.search(r"[Tt]hreads[^A-Za-z0-9_]{0,24}@?([A-Za-z0-9_]{4,})", raw_text)
    if match:
        parsed.handle = match.group(1)

    match = re.search(r"Дата рождения\s*(\d{2})\.(\d{2})\.(\d{4})", raw_text)
    if match:
        year = int(match.group(3))
        parsed.age_bucket = _age_bucket(year)
        parsed.entities.append(
            {"kind": "dob", "value": f"{match.group(3)}-{match.group(2)}-{match.group(1)}"}
        )

    for city, hints in CITY_HINTS.items():
        if city in lowered:
            parsed.cities.append(city)
            parsed.geo_hint = hints["geo_hint"]
            parsed.tz_hint = hints["tz_hint"]
            parsed.entities.append({"kind": "city", "value": city})

    for needle, category in OCCUPATION_HINTS.items():
        if needle in lowered:
            parsed.occupation_class = category
            break

    match = re.search(
        r"Фамилия возможно\s+([А-ЯЁа-яёA-Za-z/]+)", raw_text
    )
    if match:
        parsed.surname_variants = [
            item.strip() for item in match.group(1).split("/") if item.strip()
        ]

    match = re.search(
        r"женщина по имени\s+([А-ЯЁ][а-яё]+(?:\s+[А-ЯЁ][а-яё]+)?)\s+писала",
        raw_text,
    )
    if match:
        parsed.mother_name = match.group(1).strip()

    if "моя доченька" in lowered or "моя дочка" in lowered:
        parsed.family_claim = True

    if parsed.person_name:
        parsed.entities.append({"kind": "person", "value": parsed.person_name})
    if parsed.handle:
        parsed.entities.append({"kind": "handle", "value": parsed.handle})
    if parsed.mother_name:
        parsed.entities.append({"kind": "person", "value": parsed.mother_name})

    return parsed


def apply_intake(vault: Vault, case_db: CaseDB, parsed: ParsedLegend) -> dict:
    """Раскладывает разобранный текст в Vault (реальные значения) и факты графа."""
    if case_db.is_seeded():
        return {"skipped": True}

    facts: list[dict] = []
    edges: list[dict] = []
    refs: dict[str, str] = {}

    if parsed.person_name:
        c_person = vault.get_or_create("person", parsed.person_name)
        refs["person"] = c_person
        if parsed.age_bucket:
            facts.append(
                {"commitment": c_person, "key": "age_bucket", "value": parsed.age_bucket}
            )
        if parsed.geo_hint:
            facts.append(
                {"commitment": c_person, "key": "geo_hint", "value": parsed.geo_hint}
            )
        if parsed.tz_hint:
            facts.append(
                {"commitment": c_person, "key": "tz_hint", "value": parsed.tz_hint}
            )
        if parsed.occupation_class:
            facts.append(
                {
                    "commitment": c_person,
                    "key": "occupation_class",
                    "value": parsed.occupation_class,
                }
            )
        if parsed.surname_variants:
            facts.append(
                {
                    "commitment": c_person,
                    "key": "name_variant_count",
                    "value": len(parsed.surname_variants),
                }
            )
            facts.append(
                {"commitment": c_person, "key": "lang", "value": "ro"}
            )

    if parsed.handle:
        c_handle = vault.get_or_create("handle", parsed.handle)
        refs["handle"] = c_handle
        facts.append(
            {"commitment": c_handle, "key": "platform", "value": "threads"}
        )

    if parsed.mother_name:
        c_mother = vault.get_or_create("person", parsed.mother_name)
        refs["mother"] = c_mother
        facts.append(
            {"commitment": c_mother, "key": "lang", "value": "ro"}
        )

    if parsed.family_claim and "mother" in refs and "person" in refs:
        edges.append(
            {
                "from": refs["mother"],
                "to": refs["person"],
                "relation": "family_claim",
                "attrs": {"confidence": 0.6},
            }
        )

    if (
        parsed.surname_variants
        and "mother" in refs
        and "person" in refs
    ):
        mother_surname = parsed.mother_name.split()[-1] if parsed.mother_name else ""
        scores = [
            lexical_similarity(mother_surname, variant)
            for variant in parsed.surname_variants
        ]
        score = round(sum(scores) / len(scores), 2) if scores else 0.0
        if score >= 0.30:
            edges.append(
                {
                    "from": refs["mother"],
                    "to": refs["person"],
                    "relation": "surname_variant_similarity",
                    "attrs": {"score": score},
                }
            )

    case_db.insert_seed(
        facts,
        edges,
        {
            "source": "intake",
            "text_hash": parsed.raw_text_hash,
            "entities": len(parsed.entities),
        },
    )
    return {
        "seeded": True,
        "entities": len(parsed.entities),
        "facts": len(facts),
        "edges": len(edges),
    }
