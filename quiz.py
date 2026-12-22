"""Offline source-comparison quiz and persistent answer statistics."""

from __future__ import annotations

import re
from collections import defaultdict
from itertools import combinations
from typing import Any, Dict, List, Optional, Tuple

try:  # Support direct script execution and package-style imports.
    from .crossref import (
        _load_documents,
        _make_lookups,
        _path_key,
        _stem,
        _wiki_identity,
    )
    from .db import connect, init_db
except ImportError:  # pragma: no cover - used by ``python cli.py``
    from crossref import _load_documents, _make_lookups, _path_key, _stem, _wiki_identity
    from db import connect, init_db


Pair = Tuple[str, str]
_YEAR_RE = re.compile(r"(?<!\d)\d{4}(?!\d)")


def _clean(value: Any) -> str:
    if value is None:
        return ""
    return " ".join(str(value).strip().split())


def _years(document: Dict[str, Any]) -> set:
    return set(_YEAR_RE.findall(" ".join(document["dates"])))


def _document_reference(document: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "path": document["path"],
        "title": document["title"],
        "dates": list(document["dates"]),
    }


def _candidate_pairs(documents: Dict[str, Dict[str, Any]]) -> Dict[Pair, List[Dict[str, str]]]:
    """Group documents by shared entities and wiki targets."""

    path_lookup, aliases = _make_lookups(documents)
    path_by_key = {_path_key(path): path for path in documents}
    groups: Dict[Tuple[str, ...], Dict[str, Any]] = {}

    def add_to_group(key: Tuple[str, ...], descriptor: Dict[str, str], path: str) -> None:
        if key not in groups:
            groups[key] = {"descriptor": descriptor, "paths": set()}
        groups[key]["paths"].add(path)

    for path, document in documents.items():
        for entity in document["entities"]:
            kind = entity["type"] or entity["link_type"]
            if kind not in {"date", "term", "tag", "name", "legal_norm", "wikilink"}:
                continue
            entity_kind = "tag" if kind in {"term", "tag"} else kind
            normalized = (entity["normalized"] or entity["name"]).casefold()
            if not normalized:
                continue
            key = ("entity", entity_kind, normalized)
            descriptor = {
                "entity": _clean(entity["name"]),
                "entity_type": entity_kind,
            }
            add_to_group(key, descriptor, path)

        for target in document["_wiki_targets"]:
            identity = _wiki_identity(target, documents, path_lookup, aliases)
            target_path = None
            if identity.startswith("path:"):
                target_path = path_by_key.get(identity[len("path:") :])
            label = (
                documents[target_path]["title"]
                if target_path in documents
                else _clean(target) or _stem(target)
            )
            key = ("wikilink", identity)
            descriptor = {"entity": label, "entity_type": "wikilink"}
            add_to_group(key, descriptor, path)

    pairs: Dict[Pair, List[Dict[str, str]]] = defaultdict(list)
    for group in groups.values():
        for pair in combinations(sorted(group["paths"]), 2):
            descriptor = group["descriptor"]
            if descriptor not in pairs[pair]:
                pairs[pair].append(descriptor)
    return dict(pairs)


def _choose_descriptor(
    descriptors: List[Dict[str, str]], conflict: Optional[Dict[str, Any]]
) -> Dict[str, str]:
    priority = {"wikilink": 0, "tag": 1, "date": 2, "name": 3, "legal_norm": 4}
    ordered = sorted(
        descriptors,
        key=lambda item: (
            priority.get(item["entity_type"], 5),
            item["entity"].casefold(),
        ),
    )
    if conflict and conflict.get("entities"):
        conflict_names = {name.casefold() for name in conflict["entities"]}
        for descriptor in ordered:
            if descriptor["entity"].casefold() in conflict_names:
                return descriptor
    return ordered[0]


def _earlier_answer(
    first: Dict[str, Any], second: Dict[str, Any]
) -> Optional[Tuple[str, str]]:
    first_years = _years(first)
    second_years = _years(second)
    if not first_years or not second_years:
        return None
    first_min = min(int(value) for value in first_years)
    second_min = min(int(value) for value in second_years)
    if first_min == second_min:
        return None
    if first_min < second_min:
        return "1", _date_with_year(first, first_min)
    return "2", _date_with_year(second, second_min)


def _date_with_year(document: Dict[str, Any], year: int) -> str:
    for value in document["dates"]:
        if str(year) in _YEAR_RE.findall(value):
            return value
    return str(year)


def _make_question(
    pair: Pair,
    descriptors: List[Dict[str, str]],
    documents: Dict[str, Dict[str, Any]],
    conflict: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    first_path, second_path = pair
    first = documents[first_path]
    second = documents[second_path]
    descriptor = _choose_descriptor(descriptors, conflict)
    first_years = _years(first)
    second_years = _years(second)
    dates_differ = bool(first_years and second_years and first_years != second_years)
    earlier = _earlier_answer(first, second) if dates_differ else None
    references = [_document_reference(first), _document_reference(second)]
    base = {
        "entity": descriptor["entity"],
        "entity_type": descriptor["entity_type"],
        "source_paths": [first_path, second_path],
        "documents": references,
    }

    if earlier is not None:
        answer, answer_label = earlier
        prompt = (
            "Поиск подменённого года: сравните два источника. "
            f"1) {first['title']} — {', '.join(first['dates']) or 'без даты'}; "
            f"2) {second['title']} — {', '.join(second['dates']) or 'без даты'}. "
            "Какая дата более ранняя? Введите номер источника (1 или 2)."
        )
        return {
            **base,
            "kind": "year",
            "question_type": "substituted_year",
            "prompt": prompt,
            "question": prompt,
            "options": ["1", "2"],
            "answer": answer,
            "correct_answer": answer,
            "answer_label": answer_label,
            "explanation": f"Более ранняя дата: {answer_label}.",
        }

    prompt = (
        "Сопоставление источников: какая общая сущность связывает эти заметки? "
        f"1) {first['title']} ({first_path}); 2) {second['title']} ({second_path}). "
        "Введите значение сущности."
    )
    return {
        **base,
        "kind": "entity",
        "question_type": "source_comparison",
        "prompt": prompt,
        "question": prompt,
        "options": [],
        "answer": descriptor["entity"],
        "correct_answer": descriptor["entity"],
        "answer_label": descriptor["entity"],
        "explanation": f"Общая сущность: {descriptor['entity']}.",
    }


def generate_questions(db_path=None, limit: int = 5) -> List[Dict[str, Any]]:
    """Generate linked-source questions, putting date conflicts first."""

    limit = int(limit)
    if limit < 1:
        raise ValueError("Quiz limit must be a positive integer")
    init_db(db_path)
    documents = _load_documents(db_path)
    pairs = _candidate_pairs(documents)
    if not pairs:
        return []
    conflicts = find_conflicts_for_quiz(db_path)
    conflict_map = {tuple(report["paths"]): report for report in conflicts}

    def order(item):
        pair, descriptors = item
        return (0 if pair in conflict_map else 1, -len(descriptors), pair)

    questions: List[Dict[str, Any]] = []
    for pair, descriptors in sorted(pairs.items(), key=order)[:limit]:
        question = _make_question(
            pair, descriptors, documents, conflict_map.get(pair)
        )
        if question:
            questions.append(question)
    return questions


def find_conflicts_for_quiz(db_path=None):
    # Import lazily to keep the quiz module usable on its own.
    try:
        from .crossref import find_conflicts
    except ImportError:  # pragma: no cover
        from crossref import find_conflicts
    return find_conflicts(db_path)


def ensure_quiz_stats(connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS quiz_stats (
            entity TEXT NOT NULL,
            entity_type TEXT NOT NULL,
            correct INTEGER NOT NULL DEFAULT 0,
            total INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (entity, entity_type)
        )
        """
    )


def record_answer(
    entity: str, entity_type: str, correct: bool, db_path=None
) -> None:
    """Atomically add one answer to the per-entity statistics."""

    init_db(db_path)
    connection = connect(db_path)
    try:
        ensure_quiz_stats(connection)
        row = connection.execute(
            "SELECT correct, total FROM quiz_stats WHERE entity = ? AND entity_type = ?",
            (entity, entity_type),
        ).fetchone()
        correct_count = int(row[0]) if row is not None else 0
        total_count = int(row[1]) if row is not None else 0
        correct_count += 1 if correct else 0
        total_count += 1
        if row is None:
            connection.execute(
                "INSERT INTO quiz_stats(entity, entity_type, correct, total, updated_at) "
                "VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)",
                (entity, entity_type, correct_count, total_count),
            )
        else:
            connection.execute(
                "UPDATE quiz_stats SET correct = ?, total = ?, updated_at = CURRENT_TIMESTAMP "
                "WHERE entity = ? AND entity_type = ?",
                (correct_count, total_count, entity, entity_type),
            )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def get_quiz_stats(db_path=None) -> List[Dict[str, Any]]:
    init_db(db_path)
    connection = connect(db_path)
    try:
        ensure_quiz_stats(connection)
        connection.commit()
        rows = connection.execute(
            "SELECT entity, entity_type, correct, total, updated_at "
            "FROM quiz_stats ORDER BY entity_type, entity"
        ).fetchall()
    finally:
        connection.close()
    return [
        {
            "entity": row[0],
            "entity_type": row[1],
            "correct": row[2],
            "total": row[3],
            "updated_at": row[4],
        }
        for row in rows
    ]


def _answer_key(value: Any) -> str:
    text = _clean(value).casefold()
    if text.startswith("[[") and text.endswith("]]"):
        text = text[2:-2]
        text = text.split("|", 1)[0].split("#", 1)[0]
    elif text.startswith("#"):
        text = text[1:]
    return text.strip().strip("#[] ").casefold()


def _is_correct(question: Dict[str, Any], answer: Any) -> bool:
    if question["kind"] == "year":
        match = re.fullmatch(r"(?:источник\s*)?([12])[\).\]]?", _clean(answer).casefold())
        if match:
            return match.group(1) == question["answer"]
        return _answer_key(answer) == _answer_key(question["answer_label"])
    return _answer_key(answer) == _answer_key(question["answer"])


def run_quiz(
    db_path=None,
    limit: int = 5,
    dry_run: bool = False,
    input_func=None,
    output_func=None,
) -> List[Dict[str, Any]]:
    """Run a short console quiz; dry-run never calls ``input_func``."""

    if input_func is None:
        input_func = input
    if output_func is None:
        output_func = print
    questions = generate_questions(db_path, limit)
    if not questions:
        output_func("No linked document pairs found")
        return questions

    for index, question in enumerate(questions, start=1):
        output_func(f"[{index}/{len(questions)}] {question['prompt']}")
        if question["options"]:
            output_func("Options: " + ", ".join(question["options"]))
        if dry_run:
            output_func("Dry-run: answer not requested")
            continue
        try:
            answer = input_func("Your answer: ")
        except EOFError:
            output_func("Input closed; quiz stopped")
            break
        correct = _is_correct(question, answer)
        record_answer(
            question["entity"], question["entity_type"], correct, db_path=db_path
        )
        if correct:
            output_func("Correct")
        else:
            output_func(f"Incorrect. Correct answer: {question['answer_label']}")

    if not dry_run:
        for stat in get_quiz_stats(db_path):
            output_func(
                f"Quiz stats: {stat['entity']} ({stat['entity_type']}): "
                f"{stat['correct']}/{stat['total']}"
            )
    return questions


# Friendly aliases for callers using exam-oriented names.
def generate_quiz_questions(db_path=None, limit: int = 5):
    return generate_questions(db_path, limit)


def save_answer(entity: str, entity_type: str, correct: bool, db_path=None) -> None:
    record_answer(entity, entity_type, correct, db_path)
