"""Cross-reference cards and possible date conflicts for Архив-Граф.

The functions in this module are read-only.  They use the existing stage-1
schema: entity links are stored in ``links``/``entities`` and wiki links are
stored as ``links.link_type = 'wikilink'`` with a target in ``doc2``.
"""

from __future__ import annotations

import re
from collections import defaultdict
from difflib import SequenceMatcher
from itertools import combinations
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

try:  # Support direct script execution and package-style imports.
    from .db import connect
except ImportError:  # pragma: no cover - used by ``python cli.py``
    from db import connect


Document = Dict[str, Any]
Pair = Tuple[str, str]
_YEAR_RE = re.compile(r"(?<!\d)\d{4}(?!\d)")
_DATE_TOKEN_RE = re.compile(
    r"(?<!\d)(?:\d{4}\s*[-–—]\s*\d{4}"
    r"|\d{4}[-/]\d{1,2}[-/]\d{1,2}"
    r"|\d{4})(?!\d)"
)


def _clean(value: Any) -> str:
    if value is None:
        return ""
    return " ".join(str(value).strip().split())


def _key(value: Any) -> str:
    return _clean(value).casefold().replace("\\", "/")


def _path_key(value: Any) -> str:
    return _key(value).rstrip("/")


def _basename(value: Any) -> str:
    return _key(value).rsplit("/", 1)[-1]


def _stem(value: Any) -> str:
    name = _basename(value)
    return name[:-3] if name.endswith(".md") else name


def _add(values: List[str], value: Any) -> None:
    text = _clean(value)
    if text and text.casefold() not in {item.casefold() for item in values}:
        values.append(text)


def _add_date(document: Document, name: Any, normalized: Any) -> None:
    label = _clean(name) or _clean(normalized)
    if not label:
        return
    normalized_text = _clean(normalized) or label
    if not any(
        item["name"].casefold() == label.casefold()
        and item["normalized"].casefold() == normalized_text.casefold()
        for item in document["_date_items"]
    ):
        document["_date_items"].append(
            {"name": label, "normalized": normalized_text}
        )
    _add(document["dates"], label)


def _new_document(path: str, title: Any, era: Any) -> Document:
    return {
        "path": path,
        "title": _clean(title) or _stem(path),
        "era": _clean(era),
        "dates": [],
        "names": [],
        "terms": [],
        "tags": [],
        "legal_norms": [],
        "wikilinks": [],
        "entities": [],
        "_date_items": [],
        "_wiki_targets": [],
    }


def _load_documents(db_path=None) -> Dict[str, Document]:
    """Load all data needed by stage 2, then close the SQLite connection."""

    connection = connect(db_path)
    try:
        documents: Dict[str, Document] = {}
        rows = connection.execute(
            "SELECT path, title, era FROM documents ORDER BY path"
        ).fetchall()
        for path, title, era in rows:
            documents[path] = _new_document(path, title, era)

        link_rows = connection.execute(
            """
            SELECT l.doc1, l.link_type, l.doc2,
                   e.id, e.name, e.type, e.normalized
            FROM links AS l
            LEFT JOIN entities AS e ON e.id = l.entity_id
            ORDER BY l.doc1, l.rowid
            """
        ).fetchall()
        for (
            source_path,
            link_type,
            target_path,
            entity_id,
            name,
            entity_type,
            normalized,
        ) in link_rows:
            document = documents.get(source_path)
            if document is None:
                continue
            link_kind = _clean(link_type).casefold()
            kind = _clean(entity_type or link_type).casefold()
            display_name = _clean(name)

            if entity_id is not None:
                entity = {
                    "id": entity_id,
                    "name": display_name,
                    "type": kind,
                    "normalized": _clean(normalized),
                    "link_type": link_kind,
                }
                if not any(
                    item["id"] == entity_id and item["link_type"] == link_kind
                    for item in document["entities"]
                ):
                    document["entities"].append(entity)

            if kind == "date" or link_kind == "date":
                _add_date(document, display_name, normalized)
            if kind == "name" or link_kind == "name":
                _add(document["names"], display_name)
            if kind in {"term", "tag"} or link_kind in {"term", "tag"}:
                _add(document["terms"], display_name)
                if kind == "tag" or link_kind == "tag":
                    _add(document["tags"], display_name)
            if kind in {"legal_norm", "law"} or link_kind in {"legal_norm", "law"}:
                _add(document["legal_norms"], display_name)

            if link_kind == "wikilink" or kind == "wikilink":
                target = target_path or display_name
                if target:
                    _add(document["wikilinks"], target)
                    if _clean(target) not in document["_wiki_targets"]:
                        document["_wiki_targets"].append(_clean(target))

        # Older databases may have only documents.era and no date entities.
        for document in documents.values():
            if not document["_date_items"] and _YEAR_RE.search(document["era"]):
                _add_date(document, document["era"], document["era"])
        return documents
    finally:
        connection.close()


def _document_summary(document: Document) -> Dict[str, Any]:
    return {
        "path": document["path"],
        "title": document["title"],
        "era": document["era"],
        "dates": list(document["dates"]),
        "names": list(document["names"]),
        "terms": list(document["terms"]),
        "tags": list(document["tags"]),
        "legal_norms": list(document["legal_norms"]),
        "wikilinks": list(document["wikilinks"]),
    }


def _union(documents: Iterable[Document], field: str) -> List[str]:
    result: List[str] = []
    for document in documents:
        for value in document[field]:
            _add(result, value)
    return sorted(result, key=str.casefold)


def _make_lookups(
    documents: Dict[str, Document],
) -> Tuple[Dict[str, str], Dict[str, Set[str]]]:
    path_lookup: Dict[str, str] = {}
    aliases: Dict[str, Set[str]] = defaultdict(set)
    for path, document in documents.items():
        path_lookup[_path_key(path)] = path
        for value in (path, _basename(path), _stem(path), document["title"]):
            for key in {_key(value), _stem(value)}:
                if key:
                    aliases[key].add(path)
    return path_lookup, aliases


def _wiki_identity(
    target: str,
    documents: Dict[str, Document],
    path_lookup: Dict[str, str],
    aliases: Dict[str, Set[str]],
) -> str:
    keys = {_path_key(target), _key(target), _stem(target)}
    for key in keys:
        if key in path_lookup:
            return "path:" + _path_key(path_lookup[key])
    matches: Set[str] = set()
    for key in keys:
        matches.update(aliases.get(key, set()))
    if len(matches) == 1:
        return "path:" + _path_key(next(iter(matches)))
    return "raw:" + _key(target)


def _wiki_aliases(
    target: str,
    documents: Dict[str, Document],
    path_lookup: Dict[str, str],
    aliases: Dict[str, Set[str]],
) -> Set[str]:
    result = {_key(target), _path_key(target), _stem(target)}
    identity = _wiki_identity(target, documents, path_lookup, aliases)
    if identity.startswith("path:"):
        target_path = identity[len("path:") :]
        target_document = documents.get(target_path)
        if target_document is not None:
            for value in (
                target_path,
                _basename(target_path),
                _stem(target_path),
                target_document["title"],
            ):
                result.add(_key(value))
                result.add(_stem(value))
    result.discard("")
    return result


def _query_value(value: Any) -> str:
    text = _clean(value)
    if text.startswith("[[") and text.endswith("]]"):
        text = text[2:-2]
        text = text.split("|", 1)[0].split("#", 1)[0].strip()
    elif text.startswith("#"):
        text = text[1:].strip()
    return _clean(text)


def _query_keys(value: Any) -> Set[str]:
    query = _query_value(value)
    return {_key(query), _path_key(query), _stem(query)} - {""}


def _entity_matches(entity: Dict[str, Any], keys: Set[str]) -> bool:
    values = {
        _key(entity.get("name")),
        _key(entity.get("normalized")),
        _stem(entity.get("name")),
    }
    return bool(keys.intersection(values - {""}))


def _date_item_matches(item: Dict[str, str], keys: Set[str]) -> bool:
    values = {
        _key(item["name"]),
        _key(item["normalized"]),
        _stem(item["name"]),
    }
    if keys.intersection(values - {""}):
        return True
    years = set(_YEAR_RE.findall(item["name"] + " " + item["normalized"]))
    return bool(keys.intersection(years))


def build_card(
    value: str, db_path=None, entity_type: Optional[str] = None
) -> Dict[str, Any]:
    """Build a cross-reference card for a date, wiki link, tag or entity.

    ``entity_type`` may be ``date``, ``wikilink`` or ``tag``.  Without it the
    value is matched against all supported entity kinds.  Each returned
    document contains all neighbouring dates, names, terms and wiki links from
    that note, not only the matched value.
    """

    documents = _load_documents(db_path)
    path_lookup, aliases = _make_lookups(documents)
    keys = _query_keys(value)
    hint = _clean(entity_type).casefold() or None
    if hint == "term":
        hint = "tag"
    query_had_hash = _clean(value).startswith("#")
    matched: List[Tuple[Document, Set[str]]] = []
    matched_types: Set[str] = set()

    for document in documents.values():
        types: Set[str] = set()

        if hint in (None, "date"):
            for item in document["_date_items"]:
                if _date_item_matches(item, keys):
                    types.add("date")

        for entity in document["entities"]:
            kind = entity["type"] or entity["link_type"]
            if kind == "date":
                continue
            if hint == "date" or (hint == "wikilink" and kind != "wikilink"):
                continue
            if hint == "tag" and kind not in {"term", "tag"}:
                continue
            if hint not in (None, "tag", "wikilink") and hint != kind:
                continue
            if not _entity_matches(entity, keys):
                continue
            if kind in {"term", "tag"} and (hint == "tag" or query_had_hash):
                types.add("tag")
            else:
                types.add(kind)

        if hint in (None, "wikilink"):
            for target in document["_wiki_targets"]:
                target_aliases = _wiki_aliases(
                    target, documents, path_lookup, aliases
                )
                if keys.intersection(target_aliases):
                    types.add("wikilink")

        if types:
            matched_types.update(types)
            matched.append((document, types))

    matched_documents = [document for document, _ in matched]
    summaries = []
    for document, types in matched:
        summary = _document_summary(document)
        summary["matched_types"] = sorted(types)
        summaries.append(summary)

    return {
        "query": _clean(value),
        "types": sorted(matched_types),
        "count": len(summaries),
        "documents": summaries,
        "dates": _union(matched_documents, "dates"),
        "names": _union(matched_documents, "names"),
        "terms": _union(matched_documents, "terms"),
        "tags": _union(matched_documents, "tags"),
        "legal_norms": _union(matched_documents, "legal_norms"),
        "wikilinks": _union(matched_documents, "wikilinks"),
    }


def _title_key(title: str) -> str:
    text = _key(title).replace("ё", "е")
    text = re.sub(r"\[\[[^\]]+\]\]", " ", text)
    text = _DATE_TOKEN_RE.sub(" ", text)
    text = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE)
    return " ".join(text.split())


def _years(values: Iterable[Any]) -> Set[str]:
    result: Set[str] = set()
    for value in values:
        result.update(_YEAR_RE.findall(_clean(value)))
    return result


def _dates_differ(first: List[str], second: List[str]) -> bool:
    first_years = _years(first)
    second_years = _years(second)
    return bool(first_years and second_years and first_years != second_years)


def _add_candidate(
    candidates: Dict[Pair, Dict[str, Set[str]]],
    first: str,
    second: str,
    reason: str,
    value: str,
) -> None:
    pair = tuple(sorted((first, second)))
    entry = candidates.setdefault(pair, {"reasons": set(), "values": set()})
    entry["reasons"].add(reason)
    if _clean(value):
        entry["values"].add(_clean(value))


def find_conflicts(db_path=None) -> List[Dict[str, Any]]:
    """Return compact possible date-conflict reports for document pairs.

    Evidence is a shared wiki link, a shared named/legal entity, or a very
    similar event title.  Generic shared tags are deliberately not enough:
    they occur in many unrelated notes and would create false positives.
    A pair is reported only when both documents have dates and their year
    sets differ.
    """

    documents = _load_documents(db_path)
    path_lookup, aliases = _make_lookups(documents)
    candidates: Dict[Pair, Dict[str, Set[str]]] = {}

    wiki_groups: Dict[str, Set[str]] = defaultdict(set)
    wiki_values: Dict[str, Set[str]] = defaultdict(set)
    for path, document in documents.items():
        identities: Set[str] = set()
        for target in document["_wiki_targets"]:
            identity = _wiki_identity(target, documents, path_lookup, aliases)
            identities.add(identity)
            if identity.startswith("path:"):
                target_path = identity[len("path:") :]
                target_document = documents.get(target_path)
                value = (
                    target_document["title"]
                    if target_document is not None
                    else _stem(target)
                )
            else:
                value = target
            wiki_values[identity].add(value)
        for identity in identities:
            wiki_groups[identity].add(path)

    for identity, paths in wiki_groups.items():
        for first, second in combinations(sorted(paths), 2):
            _add_candidate(
                candidates,
                first,
                second,
                "shared_wikilink",
                "; ".join(sorted(wiki_values[identity])),
            )

    entity_groups: Dict[Tuple[str, str], Set[str]] = defaultdict(set)
    entity_values: Dict[Tuple[str, str], Set[str]] = defaultdict(set)
    for path, document in documents.items():
        for entity in document["entities"]:
            kind = entity["type"]
            if kind not in {"name", "legal_norm", "wikilink"}:
                continue
            normalized = _key(entity["normalized"] or entity["name"])
            if not normalized:
                continue
            group = (kind, normalized)
            entity_groups[group].add(path)
            entity_values[group].add(entity["name"])
    for group, paths in entity_groups.items():
        for first, second in combinations(sorted(paths), 2):
            _add_candidate(
                candidates,
                first,
                second,
                "shared_entity",
                "; ".join(sorted(entity_values[group])),
            )

    for first, second in combinations(sorted(documents), 2):
        first_title = _title_key(documents[first]["title"])
        second_title = _title_key(documents[second]["title"])
        if not first_title or not second_title:
            continue
        similarity = SequenceMatcher(None, first_title, second_title).ratio()
        if first_title == second_title or similarity >= 0.84:
            _add_candidate(
                candidates,
                first,
                second,
                "similar_title",
                documents[first]["title"],
            )

    reason_order = {"shared_wikilink": 0, "shared_entity": 1, "similar_title": 2}
    conflicts: List[Dict[str, Any]] = []
    for (first, second), candidate in candidates.items():
        first_dates = list(documents[first]["dates"])
        second_dates = list(documents[second]["dates"])
        if not _dates_differ(first_dates, second_dates):
            continue
        reasons = sorted(candidate["reasons"], key=reason_order.get)
        conflicts.append(
            {
                "reason": reasons[0] if len(reasons) == 1 else "multiple",
                "reasons": reasons,
                "entities": sorted(candidate["values"], key=str.casefold),
                "paths": [first, second],
                "dates": [first_dates, second_dates],
                "documents": [
                    {
                        "path": first,
                        "title": documents[first]["title"],
                        "dates": first_dates,
                    },
                    {
                        "path": second,
                        "title": documents[second]["title"],
                        "dates": second_dates,
                    },
                ],
            }
        )
    conflicts.sort(key=lambda item: item["paths"])
    return conflicts


# Descriptive aliases for callers that prefer explicit stage-2 names.
def build_crossref_card(value: str, db_path=None, entity_type=None):
    return build_card(value, db_path, entity_type)


def get_entity_card(value: str, db_path=None, entity_type=None):
    return build_card(value, db_path, entity_type)


def find_date_conflicts(db_path=None):
    return find_conflicts(db_path)


def detect_conflicts(db_path=None):
    return find_conflicts(db_path)
