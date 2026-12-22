"""Read-only Markdown importer for stage 1 of Архив-Граф.

The importer deliberately uses only the Python standard library.  It never
writes to a source note; all database changes are confined to the selected
SQLite database.
"""

from __future__ import annotations

import hashlib
import os
import re
from datetime import date
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

try:  # Support both ``python cli.py`` and package-style imports in tests.
    from .db import connect, init_db
except ImportError:  # pragma: no cover - used by the command-line script
    from db import connect, init_db


Metadata = Dict[str, Any]


def _split_inline_list(value: str) -> List[str]:
    parts: List[str] = []
    start = 0
    quote: Optional[str] = None
    escaped = False
    for index, char in enumerate(value):
        if quote is not None:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
        elif char in "'\"":
            quote = char
        elif char == ",":
            parts.append(value[start:index])
            start = index + 1
    parts.append(value[start:])
    return parts


def _parse_scalar(value: str) -> Any:
    value = value.strip()
    if not value:
        return None
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        quote = value[0]
        return value[1:-1].replace("\\" + quote, quote)
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(part) for part in _split_inline_list(inner)]
    return value


def _parse_simple_yaml(text: str) -> Metadata:
    """Parse the small YAML subset used by Obsidian note frontmatter.

    It supports scalar values, inline lists and simple block lists.  Complex
    YAML objects are intentionally left as strings rather than requiring a
    third-party package.
    """

    result: Metadata = {}
    current_key: Optional[str] = None
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        stripped = line.strip()
        if stripped.startswith("-") and current_key is not None:
            item = stripped[1:].strip()
            if not isinstance(result.get(current_key), list):
                result[current_key] = []
            result[current_key].append(_parse_scalar(item))
            continue
        if ":" not in stripped:
            continue
        key, value = stripped.split(":", 1)
        key = key.strip().strip("'\"")
        value = value.strip()
        if value:
            result[key] = _parse_scalar(value)
            current_key = None
        else:
            result[key] = []
            current_key = key
    return result


def _split_frontmatter(text: str) -> Tuple[Metadata, str]:
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return {}, text
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            frontmatter = _parse_simple_yaml("".join(lines[1:index]))
            return frontmatter, "".join(lines[index + 1 :])
    # An unclosed frontmatter block is treated as ordinary Markdown.
    return {}, text


def _as_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        values: Iterable[Any] = value
    else:
        values = [value]
    result: List[str] = []
    for item in values:
        if item is None:
            continue
        text = str(item).strip()
        if text:
            result.append(text)
    return result


def _metadata_values(frontmatter: Metadata, *keys: str) -> List[str]:
    values: List[str] = []
    for key in keys:
        values.extend(_as_list(frontmatter.get(key)))
    return values


def _first_text(frontmatter: Metadata, *keys: str) -> str:
    for key in keys:
        value = frontmatter.get(key)
        if isinstance(value, (list, tuple)):
            value = value[0] if value else None
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def parse_date_range(value: Any) -> Optional[Dict[str, Any]]:
    """Return a year/range or ISO date, or ``None`` for invalid input."""

    text = str(value).strip().strip("'\"")
    range_match = re.fullmatch(r"(\d{4})\s*[-–—]\s*(\d{4})", text)
    if range_match:
        start, end = (int(part) for part in range_match.groups())
        if start > end:
            return None
        return {"start": start, "end": end, "label": f"{start}-{end}"}

    year_match = re.fullmatch(r"(\d{4})", text)
    if year_match:
        year = int(year_match.group(1))
        return {"start": year, "end": year, "label": str(year)}

    iso_match = re.fullmatch(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", text)
    if iso_match:
        try:
            parsed = date(*(int(part) for part in iso_match.groups()))
        except ValueError:
            return None
        iso = parsed.isoformat()
        return {"start": iso, "end": iso, "label": iso}
    return None


_DATE_TOKEN_RE = re.compile(
    r"(?<!\d)(?:\d{4}\s*[-–—]\s*\d{4}"
    r"|\d{4}[-/]\d{1,2}[-/]\d{1,2}"
    r"|(?:1[0-9]{3}|20[0-9]{3}))\b"
)


def _extract_dates(frontmatter: Metadata, body: str) -> List[Dict[str, Any]]:
    candidates = _metadata_values(
        frontmatter, "date", "dates", "era", "period", "epoch", "years"
    )
    candidates.append(body)
    result: List[Dict[str, Any]] = []
    seen = set()
    for candidate in candidates:
        for match in _DATE_TOKEN_RE.finditer(str(candidate)):
            parsed = parse_date_range(match.group(0))
            if parsed is None:
                continue
            key = (str(parsed["start"]), str(parsed["end"]), parsed["label"])
            if key not in seen:
                seen.add(key)
                result.append(parsed)
    return result


def _clean_tag(value: Any) -> str:
    return str(value).strip().lstrip("#").strip().strip(".,;:!?")


def _extract_tags(frontmatter: Metadata, body: str) -> List[str]:
    result: List[str] = []
    seen = set()

    def add(value: Any) -> None:
        tag = _clean_tag(value)
        if tag and tag.casefold() not in seen:
            seen.add(tag.casefold())
            result.append(tag)

    for value in _metadata_values(frontmatter, "tags", "tag"):
        add(value)

    metadata_line = re.compile(
        r"^\s*#?\s*(?:date|dates|era|period|title|category|tags?|names?|people|laws?|legal_norms?|norms?|terms?)\s*:",
        re.IGNORECASE,
    )
    for line in body.splitlines():
        if metadata_line.match(line):
            continue
        for match in re.finditer(r"(?<![\w#])#([\w-]+)", line, re.UNICODE):
            add(match.group(1))
    return result


_WIKI_LINK_RE = re.compile(r"\[\[([^\[\]\n]+)\]\]")


def _extract_wiki_links(body: str) -> List[str]:
    result: List[str] = []
    seen = set()
    for match in _WIKI_LINK_RE.finditer(body):
        # [[note|alias]] and [[note#heading]] both refer to the note target.
        target = match.group(1).split("|", 1)[0].split("#", 1)[0].strip()
        if target and target.casefold() not in seen:
            seen.add(target.casefold())
            result.append(target)
    return result


_PROPER_NAME_RE = re.compile(
    r"(?<![\w-])([A-ZА-ЯЁ][\w'-]*(?:\s+[A-ZА-ЯЁ][\w'-]*)+)",
    re.UNICODE,
)
_NAME_LINE_RE = re.compile(
    r"^\s*#?\s*(?:names?|people|persons?)\s*:\s*(.+)$", re.IGNORECASE
)


def _extract_names(frontmatter: Metadata, body: str) -> List[str]:
    result: List[str] = []
    seen = set()

    def add(value: Any) -> None:
        name = " ".join(str(value).strip().split())
        if name and name.casefold() not in seen:
            seen.add(name.casefold())
            result.append(name)

    for value in _metadata_values(frontmatter, "names", "name", "people", "persons", "person"):
        add(value)

    for line in body.splitlines():
        name_line = _NAME_LINE_RE.match(line)
        if name_line:
            for value in _as_list(_parse_scalar(name_line.group(1))):
                add(value)
            continue
        if line.lstrip().startswith("#"):
            continue
        for match in _PROPER_NAME_RE.finditer(line):
            add(match.group(1))
    return result


_LEGAL_LINE_RE = re.compile(
    r"^\s*#?\s*(?:laws?|legal_norms?|norms?)\s*:\s*(.+)$", re.IGNORECASE
)
_LEGAL_RES = (
    re.compile(r"\b\d{1,4}\s+ФЗ\b", re.IGNORECASE),
    re.compile(r"\b(?:ГК|УК|КоАП)\s+РФ\b", re.IGNORECASE),
    re.compile(r"\b(?:Закон|Декрет)\s+(?:о\s+)?[^.\n;]{2,80}", re.IGNORECASE),
)


def _extract_legal_norms(frontmatter: Metadata, body: str) -> List[str]:
    result: List[str] = []
    seen = set()

    def add(value: Any) -> None:
        norm = " ".join(str(value).strip().split()).strip(" .,;")
        if norm and norm.casefold() not in seen:
            seen.add(norm.casefold())
            result.append(norm)

    for value in _metadata_values(
        frontmatter, "laws", "law", "legal_norms", "legal_norm", "norms"
    ):
        add(value)

    for line in body.splitlines():
        legal_line = _LEGAL_LINE_RE.match(line)
        if legal_line:
            for value in _as_list(_parse_scalar(legal_line.group(1))):
                add(value)
            continue
        for pattern in _LEGAL_RES:
            for match in pattern.finditer(line):
                add(match.group(0))
    return result


def _extract_entities(
    dates: List[Dict[str, Any]],
    names: List[str],
    tags: List[str],
    terms: List[str],
    legal_norms: List[str],
) -> List[Dict[str, str]]:
    entities: List[Dict[str, str]] = []
    seen = set()

    def add(name: str, entity_type: str, normalized: str) -> None:
        name = " ".join(name.strip().split())
        if not name:
            return
        key = (entity_type, name.casefold(), normalized.casefold())
        if key in seen:
            return
        seen.add(key)
        entities.append(
            {
                "name": name,
                "type": entity_type,
                "normalized": normalized,
                "link_type": entity_type,
            }
        )

    for item in dates:
        add(item["label"], "date", f"{item['start']}:{item['end']}")
    for name in names:
        add(name, "name", name.casefold())
    for tag in tags:
        add(tag, "term", tag.casefold())
    for term in terms:
        add(term, "term", term.casefold())
    for norm in legal_norms:
        add(norm, "legal_norm", norm.casefold())
    return entities


def parse_md_file(file_path: os.PathLike) -> Dict[str, Any]:
    """Read and parse one UTF-8 Markdown file without modifying it."""

    path = Path(file_path).resolve()
    raw = path.read_bytes()
    text = raw.decode("utf-8-sig")
    frontmatter, body = _split_frontmatter(text)

    headings = [
        match.group(1).strip()
        for match in re.finditer(
            r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", body, re.MULTILINE
        )
    ]
    title = _first_text(frontmatter, "title") or (
        headings[0] if headings else path.stem
    )
    dates = _extract_dates(frontmatter, body)
    tags = _extract_tags(frontmatter, body)
    names = _extract_names(frontmatter, body)
    legal_norms = _extract_legal_norms(frontmatter, body)
    terms = _metadata_values(frontmatter, "terms", "term")
    wiki_links = _extract_wiki_links(body)
    content_hash = hashlib.sha256(raw).hexdigest()

    return {
        "path": str(path),
        "title": title,
        "era": _first_text(frontmatter, "era", "period", "epoch")
        or (dates[0]["label"] if dates else ""),
        "category": _first_text(frontmatter, "category") or "markdown",
        "date": dates[0]["label"] if dates else None,
        "dates": dates,
        "tags": tags,
        "terms": terms,
        "names": names,
        "legal_norms": legal_norms,
        "links": wiki_links,
        "headings": headings,
        "entities": _extract_entities(dates, names, tags, terms, legal_norms),
        "hash": content_hash,
        "content_hash": content_hash,
        "content": text,
        "frontmatter": frontmatter,
    }


def _delete_old_links(connection, path: str) -> None:
    old_entity_ids = [
        row[0]
        for row in connection.execute(
            "SELECT DISTINCT entity_id FROM links "
            "WHERE doc1 = ? AND entity_id IS NOT NULL",
            (path,),
        ).fetchall()
    ]
    connection.execute("DELETE FROM links WHERE doc1 = ?", (path,))
    # Remove only entities that became orphaned because of this document.
    for entity_id in old_entity_ids:
        still_used = connection.execute(
            "SELECT 1 FROM links WHERE entity_id = ? LIMIT 1", (entity_id,)
        ).fetchone()
        if still_used is None:
            connection.execute("DELETE FROM entities WHERE id = ?", (entity_id,))


def _get_or_create_entity(connection, entity: Dict[str, str]) -> int:
    values = (entity["name"], entity["type"], entity["normalized"])
    row = connection.execute(
        "SELECT id FROM entities WHERE name = ? AND type = ? AND normalized IS ?",
        values,
    ).fetchone()
    if row is not None:
        return int(row[0])
    cursor = connection.execute(
        "INSERT INTO entities(name, type, normalized) VALUES (?, ?, ?)", values
    )
    return int(cursor.lastrowid)


def _insert_link(
    connection,
    source_path: str,
    entity_id: Optional[int],
    link_type: str,
    target_path: Optional[str] = None,
) -> None:
    exists = connection.execute(
        "SELECT 1 FROM links WHERE doc1 = ? AND entity_id IS ? "
        "AND link_type = ? AND doc2 IS ?",
        (source_path, entity_id, link_type, target_path),
    ).fetchone()
    if exists is None:
        connection.execute(
            "INSERT INTO links(doc1, entity_id, link_type, doc2) VALUES (?, ?, ?, ?)",
            (source_path, entity_id, link_type, target_path),
        )


def _import_one(connection, data: Dict[str, Any]) -> str:
    path = data["path"]
    existing = connection.execute(
        "SELECT content_hash, content FROM documents WHERE path = ?", (path,)
    ).fetchone()
    fts_row = connection.execute(
        "SELECT rowid FROM documents_fts WHERE path = ?", (path,)
    ).fetchone()
    if (
        existing is not None
        and existing[0] == data["content_hash"]
        and existing[1] == data["content"]
        and fts_row is not None
    ):
        return "skipped"

    if existing is not None:
        _delete_old_links(connection, path)
        connection.execute(
            "UPDATE documents SET title = ?, era = ?, category = ?, "
            "content_hash = ?, content = ? WHERE path = ?",
            (
                data["title"],
                data["era"],
                data["category"],
                data["content_hash"],
                data["content"],
                path,
            ),
        )
        connection.execute("DELETE FROM documents_fts WHERE path = ?", (path,))
    else:
        connection.execute(
            "INSERT INTO documents(path, title, era, category, content_hash, content) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                path,
                data["title"],
                data["era"],
                data["category"],
                data["content_hash"],
                data["content"],
            ),
        )

    connection.execute(
        "INSERT INTO documents_fts(path, title, content) VALUES (?, ?, ?)",
        (path, data["title"], data["content"]),
    )
    for entity in data["entities"]:
        entity_id = _get_or_create_entity(connection, entity)
        _insert_link(connection, path, entity_id, entity["link_type"])
    for target in data["links"]:
        _insert_link(connection, path, None, "wikilink", target)
    return "imported"


def _resolve_wiki_links(connection) -> None:
    """Resolve known note targets while leaving unresolved links intact."""

    lookup: Dict[str, str] = {}
    for path, title in connection.execute("SELECT path, title FROM documents").fetchall():
        for value in (path, Path(path).name, Path(path).stem, title):
            if value:
                lookup.setdefault(str(value).casefold(), path)
    rows = connection.execute(
        "SELECT rowid, doc2 FROM links "
        "WHERE link_type = 'wikilink' AND doc2 IS NOT NULL"
    ).fetchall()
    for rowid, target in rows:
        resolved = lookup.get(str(target).strip().casefold())
        if resolved is not None:
            connection.execute(
                "UPDATE links SET doc2 = ? WHERE rowid = ?", (resolved, rowid)
            )


def _markdown_files(source: Path) -> List[Path]:
    if source.is_file():
        if source.suffix.lower() != ".md":
            raise ValueError(f"Not a Markdown file: {source}")
        return [source]
    if not source.is_dir():
        raise FileNotFoundError(f"Import path does not exist: {source}")
    files: List[Path] = []
    for root, dirs, names in os.walk(str(source), followlinks=False):
        dirs.sort()
        for name in sorted(names):
            candidate = Path(root) / name
            if candidate.suffix.lower() == ".md" and candidate.is_file():
                files.append(candidate)
    return files


def import_directory(directory: os.PathLike, db_path: Optional[os.PathLike] = None) -> Dict[str, Any]:
    """Import a Markdown file or a directory tree incrementally."""

    source = Path(directory).resolve()
    files = _markdown_files(source)
    database = init_db(db_path)
    connection = connect(database)
    imported = 0
    skipped = 0
    try:
        for file_path in files:
            data = parse_md_file(file_path)
            outcome = _import_one(connection, data)
            if outcome == "imported":
                imported += 1
            else:
                skipped += 1
        _resolve_wiki_links(connection)
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
    return {
        "db_path": str(database),
        "total": len(files),
        "imported": imported,
        "skipped": skipped,
    }
