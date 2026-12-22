"""Generate a fully self-contained, offline HTML report for Архив-Граф.

The report contains its own CSS, JSON and JavaScript.  It does not load any
resource from the network and can be opened directly from disk.
"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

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


_URL_RE = re.compile(r"https?://[^\s<\"']+", re.IGNORECASE)
_FETCH_RE = re.compile(r"\bfetch\b", re.IGNORECASE)
_XHR_RE = re.compile(r"xmlhttprequest", re.IGNORECASE)
_YEAR_RE = re.compile(r"(?<!\d)\d{4}(?!\d)")


def _clean(value: Any) -> str:
    if value is None:
        return ""
    return " ".join(str(value).strip().split())


def _safe_text(value: Any) -> str:
    """Remove network references from dynamic text before embedding it."""

    text = _clean(value)
    text = _URL_RE.sub("[local]", text)
    text = _FETCH_RE.sub("[local]", text)
    text = _XHR_RE.sub("[local]", text)
    return text


def _safe_data(value: Any) -> Any:
    if isinstance(value, dict):
        return {_safe_text(key): _safe_data(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe_data(item) for item in value]
    if isinstance(value, str):
        return _safe_text(value)
    return value


def _json_script(data: Any) -> str:
    # Escaping '<' also prevents a source note from closing the script tag.
    return (
        json.dumps(_safe_data(data), ensure_ascii=False, separators=(",", ":"))
        .replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _quote_source(content: str) -> str:
    """Remove note metadata and Markdown syntax from a citation."""

    text = "" if content is None else str(content)
    text = re.sub(
        r"\A---[ \t]*\r?\n.*?\r?\n---[ \t]*(?:\r?\n|\Z)",
        "",
        text,
        count=1,
        flags=re.S,
    )

    def wiki_replacement(match: re.Match) -> str:
        value = match.group(1)
        if "|" in value:
            return value.split("|", 1)[1]
        return value.split("#", 1)[0]

    text = re.sub(r"\[\[([^\[\]]+)\]\]", wiki_replacement, text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"(?m)^\s{0,3}#{1,6}\s+", "", text)
    text = re.sub(r"(?m)^\s*>\s?", "", text)
    text = re.sub(r"(?m)^\s*[-+*]\s+", "", text)
    return text.replace("**", "").replace("__", "").replace("~~", "").replace("`", "")


def _quote(content: str, needle: str = "", limit: int = 240) -> str:
    text = _clean(_quote_source(content))
    if not text:
        return "Цитата отсутствует"
    needle_text = _clean(needle)
    if needle_text:
        index = text.casefold().find(needle_text.casefold())
        if index >= 0:
            start = max(0, index - 70)
            end = min(len(text), index + limit)
            return text[start:end].strip()
    return text[:limit]


def _load_export_documents(db_path=None) -> Dict[str, Dict[str, Any]]:
    """Load graph data and close both SQLite connections before returning."""

    documents = _load_documents(db_path)
    connection = connect(db_path)
    try:
        rows = connection.execute(
            "SELECT path, title, era, category, content FROM documents ORDER BY path"
        ).fetchall()
    finally:
        connection.close()
    for path, title, era, category, content in rows:
        document = documents.get(path)
        if document is None:
            continue
        document["title"] = _clean(title) or document["title"]
        document["period"] = _clean(era)
        document["category"] = _clean(category) or "markdown"
        document["content"] = content or ""
    return documents


def _years_for_document(document: Dict[str, Any]) -> List[int]:
    years: set = set()
    for item in document["_date_items"]:
        normalized = item["normalized"]
        parts = normalized.split(":")
        if (
            len(parts) == 2
            and re.fullmatch(r"\d{4}", parts[0])
            and re.fullmatch(r"\d{4}", parts[1])
        ):
            start, end = int(parts[0]), int(parts[1])
            if start <= end and end - start <= 200:
                years.update(range(start, end + 1))
            else:
                years.update((start, end))
        else:
            years.update(int(value) for value in _YEAR_RE.findall(item["name"]))
    return sorted(years)


def _short(value: str, limit: int = 28) -> str:
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _build_graph(documents: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    path_lookup, aliases = _make_lookups(documents)
    path_by_key = {_path_key(path): path for path in documents}
    document_nodes: List[Dict[str, Any]] = []
    document_ids: Dict[str, str] = {}
    entity_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
    edge_refs: List[Tuple[str, Tuple[str, str], str]] = []
    wiki_target_refs: List[Tuple[Tuple[str, str], str]] = []

    for index, (path, document) in enumerate(sorted(documents.items())):
        node_id = f"doc-{index}"
        document_ids[path] = node_id
        document["node_id"] = node_id
        years = _years_for_document(document)
        search_text = " ".join(
            [
                document["title"],
                path,
                document.get("category", ""),
                document.get("period", ""),
                document.get("content", ""),
                " ".join(document["dates"]),
                " ".join(document["names"]),
                " ".join(document["terms"]),
                " ".join(document["wikilinks"]),
            ]
        )
        document_nodes.append(
            {
                "id": node_id,
                "kind": "document",
                "label": document["title"],
                "path": path,
                "category": document.get("category", "markdown"),
                "period": document.get("period", ""),
                "dates": list(document["dates"]),
                "timelineLabels": list(document["dates"]) or [str(year) for year in years],
                "names": list(document["names"]),
                "terms": list(document["terms"]),
                "wikilinks": list(document["wikilinks"]),
                "quote": _quote(document.get("content", "")),
                "content": document.get("content", ""),
                "search": search_text,
                "years": years,
                "yearStart": years[0] if years else None,
                "yearEnd": years[-1] if years else None,
            }
        )

    def get_entity(kind: str, key: str, label: str, source_path: str, quote: str) -> Tuple[str, str]:
        map_key = (kind, key)
        if map_key not in entity_map:
            entity_map[map_key] = {
                "kind": kind,
                "label": label,
                "quotes": [],
                "documents": [],
            }
        entity = entity_map[map_key]
        if quote not in entity["quotes"]:
            entity["quotes"].append(quote)
        if source_path not in entity["documents"]:
            entity["documents"].append(source_path)
        return map_key

    for path, document in sorted(documents.items()):
        source_id = document_ids[path]
        content = document.get("content", "")
        for item in document["_date_items"]:
            label = item["name"]
            key = (item["normalized"] or label).casefold()
            map_key = get_entity("date", key, label, path, _quote(content, label))
            edge_refs.append((path, map_key, "date"))

        for entity in document["entities"]:
            kind = entity["type"]
            if kind not in {"term", "tag"}:
                continue
            label = entity["name"]
            key = (entity["normalized"] or label).casefold()
            map_key = get_entity("tag", key, label, path, _quote(content, label))
            edge_refs.append((path, map_key, "tag"))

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
            map_key = get_entity(
                "wikilink", identity, label, path, _quote(content, target or label)
            )
            edge_refs.append((path, map_key, "wikilink"))
            if target_path is not None:
                wiki_target_refs.append((map_key, target_path))

    entity_items = sorted(
        entity_map.items(),
        key=lambda item: (item[1]["kind"], item[1]["label"].casefold(), item[0][1]),
    )
    entity_ids: Dict[Tuple[str, str], str] = {}
    entity_nodes: List[Dict[str, Any]] = []
    for index, (map_key, entity) in enumerate(entity_items):
        node_id = f"entity-{index}"
        entity_ids[map_key] = node_id
        entity_nodes.append(
            {
                "id": node_id,
                "kind": entity["kind"],
                "label": entity["label"],
                "quote": entity["quotes"][0] if entity["quotes"] else "Связанная сущность",
                "quotes": entity["quotes"][:3],
                "documents": entity["documents"],
            }
        )

    edges: List[Dict[str, str]] = []
    edge_keys = set()

    def add_edge(source: str, target: str, kind: str) -> None:
        key = (source, target, kind)
        if key not in edge_keys:
            edge_keys.add(key)
            edges.append({"source": source, "target": target, "type": kind})

    for source_path, map_key, kind in edge_refs:
        add_edge(document_ids[source_path], entity_ids[map_key], kind)
    for map_key, target_path in wiki_target_refs:
        if target_path in document_ids:
            add_edge(entity_ids[map_key], document_ids[target_path], "wikilink_target")

    # Documents stay in two columns; entity types get separate columns.
    for index, node in enumerate(document_nodes):
        node["x"] = 140 + (index % 2) * 230
        node["y"] = 70 + (index // 2) * 105
    entity_columns = {"date": 480, "tag": 680, "wikilink": 850}
    entity_rows = {}
    for node in entity_nodes:
        kind = node["kind"]
        row = entity_rows.get(kind, 0)
        node["x"] = entity_columns.get(kind, 850)
        node["y"] = 70 + row * 100
        entity_rows[kind] = row + 1
    rows = max(
        [(len(document_nodes) + 1) // 2]
        + list(entity_rows.values())
        + [1]
    )
    height = max(650, 100 + rows * 105)

    all_years = sorted(
        {year for node in document_nodes for year in node["years"]}
    )
    categories = sorted(
        {node["category"] for node in document_nodes if node["category"]},
        key=str.casefold,
    )
    return {
        "nodes": document_nodes + entity_nodes,
        "edges": edges,
        "documents": document_nodes,
        "years": all_years,
        "categories": categories,
        "height": height,
    }


def _static_svg(data: Dict[str, Any]) -> str:
    nodes = {node["id"]: node for node in data["nodes"]}
    parts = [
        f'<svg id="graph-svg" class="graph-svg" viewBox="0 0 1000 {data["height"]}" '
        'role="img" aria-label="Граф связей документов и сущностей">',
        '<g id="graph-edges">',
    ]
    for edge in data["edges"]:
        source = nodes.get(edge["source"])
        target = nodes.get(edge["target"])
        if source is None or target is None:
            continue
        parts.append(
            f'<line x1="{source["x"]}" y1="{source["y"]}" '
            f'x2="{target["x"]}" y2="{target["y"]}" '
            f'class="edge {html.escape(edge["type"], quote=True)}" '
            f'data-source="{html.escape(edge["source"], quote=True)}" '
            f'data-target="{html.escape(edge["target"], quote=True)}"></line>'
        )
    parts.append('</g><g id="graph-nodes">')
    for node in data["nodes"]:
        radius = 22 if node["kind"] == "document" else 16
        label = html.escape(_short(node["label"]), quote=False)
        title = html.escape(node.get("quote", node["label"]), quote=False)
        parts.append(
            f'<g class="node {html.escape(node["kind"], quote=True)}" '
            f'data-node-id="{html.escape(node["id"], quote=True)}" '
            f'transform="translate({node["x"]} {node["y"]})" tabindex="0" role="button">'
            f'<circle r="{radius}"></circle>'
            f'<text y="36" text-anchor="middle">{label}</text>'
            f'<title>{title}</title></g>'
        )
    if not data["nodes"]:
        parts.append('<text x="30" y="50" class="empty">No documents</text>')
    parts.extend(["</g></svg>"])
    return "".join(parts)


_HTML_TEMPLATE = """<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Архив-Граф — локальный отчёт</title>
<style>
:root { color-scheme: light; font-family: Arial, sans-serif; }
* { box-sizing: border-box; }
body { margin: 0; background: #f5f7fb; color: #172033; }
header { padding: 20px 28px 10px; }
h1 { margin: 0 0 6px; font-size: 26px; }
header p { margin: 0; color: #59667a; }
.tabs { display: flex; gap: 8px; padding: 10px 28px; border-bottom: 1px solid #d9e0eb; }
.tab { border: 1px solid #b8c4d6; background: #fff; padding: 10px 14px; border-radius: 7px; cursor: pointer; }
.tab.active { background: #244a83; color: #fff; border-color: #244a83; }
main { padding: 18px 28px 30px; }
.tab-panel[hidden] { display: none; }
.graph-layout { display: grid; grid-template-columns: minmax(0, 3fr) minmax(230px, 1fr); gap: 16px; }
.graph-wrap, .card, .filters, .timeline { background: #fff; border: 1px solid #d9e0eb; border-radius: 10px; }
.graph-wrap { overflow: auto; min-height: 420px; }
.graph-toolbar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; padding: 10px; background: #fff; border: 1px solid #d9e0eb; border-radius: 10px 10px 0 0; }
.graph-toolbar input { min-width: 190px; padding: 7px; border: 1px solid #b8c4d6; border-radius: 5px; }
.graph-toolbar button { padding: 7px 10px; border: 1px solid #b8c4d6; border-radius: 5px; background: #fff; cursor: pointer; }
.graph-legend { display: flex; flex-wrap: wrap; gap: 12px; padding: 8px 10px; background: #fff; border: 1px solid #d9e0eb; border-top: 0; color: #59667a; font-size: 12px; }
.legend-item { display: inline-flex; align-items: center; gap: 4px; }
.legend-dot { display: inline-block; width: 10px; height: 10px; border-radius: 50%; background: #dbe7f7; border: 1px solid #315f9b; }
.legend-dot.document { background: #244a83; }
.legend-dot.date { background: #fff0c2; border-color: #a36b00; }
.legend-dot.tag { background: #dcf3e4; border-color: #28734a; }
.legend-dot.wikilink { background: #f1def8; border-color: #79429a; }
.graph-count, .timeline-count { color: #59667a; font-size: 13px; padding: 8px 0; }
.graph-svg { display: block; width: 100%; min-width: 720px; height: auto; background: #fbfcfe; }
.edge { stroke: #b2bdcc; stroke-width: 1.5; }
.edge.highlight { stroke: #e07a22; stroke-width: 4; }
.node { cursor: pointer; outline: none; }
.node circle { fill: #dbe7f7; stroke: #315f9b; stroke-width: 2; }
.node.document circle { fill: #244a83; stroke: #172f55; }
.node.date circle { fill: #fff0c2; stroke: #a36b00; }
.node.tag circle { fill: #dcf3e4; stroke: #28734a; }
.node.wikilink circle { fill: #f1def8; stroke: #79429a; }
.node text { font-size: 12px; fill: #172033; pointer-events: none; }
.node.document text { fill: #172033; font-weight: bold; }
.node.highlight circle { stroke: #e07a22; stroke-width: 5; }
.node.dimmed { opacity: .25; }
.node:focus circle { stroke: #e07a22; stroke-width: 5; }
.card { padding: 16px; align-self: start; }
.card h2 { margin-top: 0; font-size: 20px; }
.card blockquote { margin: 12px 0; padding: 10px; background: #f3f6fa; border-left: 4px solid #315f9b; white-space: pre-wrap; }
#card-kind { color: #59667a; text-transform: uppercase; font-size: 12px; }
#card-links { color: #405069; line-height: 1.4; }
.filters { display: flex; flex-wrap: wrap; gap: 12px; padding: 14px; margin-bottom: 16px; }
.filters label { display: flex; flex-direction: column; gap: 5px; font-size: 13px; color: #405069; }
.filters input, .filters select { min-width: 120px; padding: 7px; border: 1px solid #b8c4d6; border-radius: 5px; background: #fff; }
#timeline-search { min-width: 220px; }
.timeline { padding: 14px; }
.timeline-row { display: grid; grid-template-columns: 90px 1fr; gap: 12px; padding: 10px 0; border-left: 4px solid #315f9b; margin-left: 35px; }
.timeline-year { font-weight: bold; color: #244a83; padding-top: 8px; }
.timeline-items { display: flex; flex-wrap: wrap; gap: 8px; }
.timeline-card { display: flex; flex-direction: column; gap: 4px; text-align: left; padding: 9px 12px; border: 1px solid #c5d1e2; border-radius: 7px; background: #f8faff; cursor: pointer; }
.timeline-card span { color: #59667a; font-size: 12px; }
.empty, .timeline-empty { color: #59667a; padding: 20px; }
@media (max-width: 850px) { .graph-layout { grid-template-columns: 1fr; } main, .tabs, header { padding-left: 14px; padding-right: 14px; } }
</style>
</head>
<body>
<header><h1>Архив-Граф</h1><p>Полностью локальный автономный отчёт</p></header>
<nav class="tabs" role="tablist" aria-label="Разделы отчёта">
<button id="tab-graph" class="tab active" type="button" role="tab" aria-selected="true" data-tab="graph">Интерактивный граф связей</button>
<button id="tab-timeline" class="tab" type="button" role="tab" aria-selected="false" data-tab="timeline">Временная шкала</button>
</nav>
<main>
<section id="panel-graph" class="tab-panel" data-panel="graph" role="tabpanel">
<div class="graph-layout">
<div>
<div class="graph-toolbar">
<input id="graph-search" type="search" placeholder="Поиск по графу" aria-label="Поиск по графу">
<button id="graph-zoom-in" type="button" title="Приблизить">+</button>
<button id="graph-zoom-out" type="button" title="Отдалить">−</button>
<button id="graph-fit" type="button">Весь граф</button>
<span id="graph-count" class="graph-count"></span>
</div>
<div id="graph-legend" class="graph-legend" aria-label="Легенда графа">
<span class="legend-item"><span class="legend-dot document"></span>Документ</span>
<span class="legend-item"><span class="legend-dot date"></span>Дата</span>
<span class="legend-item"><span class="legend-dot tag"></span>Тег</span>
<span class="legend-item"><span class="legend-dot wikilink"></span>Вики-ссылка</span>
</div>
<div class="graph-wrap">__STATIC_SVG__</div>
</div>
<aside id="card" class="card" aria-live="polite">
<h2 id="card-title">Карточка</h2><p id="card-kind"></p>
<blockquote id="card-quote">Выберите узел графа, чтобы увидеть цитату и соседние связи.</blockquote>
<p id="card-links"></p>
</aside>
</div>
</section>
<section id="panel-timeline" class="tab-panel" data-panel="timeline" role="tabpanel" hidden>
<div class="filters">
<label>От года <input id="year-from" type="number" step="1"></label>
<label>До года <input id="year-to" type="number" step="1"></label>
<label>Категория <select id="category-filter">__CATEGORY_OPTIONS__</select></label>
<label>Period / era <input id="period-filter" type="text" placeholder="period или era"></label>
<label>Поиск <input id="timeline-search" type="search" placeholder="Название, путь или текст"></label>
</div>
<div id="timeline-count" class="timeline-count" aria-live="polite"></div>
<div id="timeline" class="timeline" aria-live="polite"></div>
</section>
</main>
<script id="archive-data" type="application/json">__DATA_JSON__</script>
<script>
(() => {
'use strict';
const data = JSON.parse(document.getElementById('archive-data').textContent);
const svg = document.getElementById('graph-svg');
const svgNamespace = svg.namespaceURI;
const makeSvg = name => document.createElementNS(svgNamespace, name);
const byId = new Map(data.nodes.map(node => [node.id, node]));
const edgeGroup = document.getElementById('graph-edges');
const nodeGroup = document.getElementById('graph-nodes');
const cardTitle = document.getElementById('card-title');
const cardKind = document.getElementById('card-kind');
const cardQuote = document.getElementById('card-quote');
const cardLinks = document.getElementById('card-links');
const timeline = document.getElementById('timeline');
const fromInput = document.getElementById('year-from');
const toInput = document.getElementById('year-to');
const categoryFilter = document.getElementById('category-filter');
const periodInput = document.getElementById('period-filter');
const searchInput = document.getElementById('timeline-search');
const graphSearch = document.getElementById('graph-search');
const graphCount = document.getElementById('graph-count');
const timelineCount = document.getElementById('timeline-count');
let graphZoom = 1;

function shortLabel(value) {
    return value.length > 28 ? value.slice(0, 27) + '…' : value;
}

function selectNode(node) {
    if (!node) return;
    const related = new Set([node.id]);
    data.edges.forEach(edge => {
        if (edge.source === node.id || edge.target === node.id) {
            related.add(edge.source);
            related.add(edge.target);
        }
    });
    nodeGroup.querySelectorAll('.node').forEach(element => {
        const active = related.has(element.dataset.nodeId);
        element.classList.toggle('highlight', active);
        element.classList.toggle('dimmed', !active);
    });
    edgeGroup.querySelectorAll('.edge').forEach(element => {
        const active = element.dataset.source === node.id || element.dataset.target === node.id;
        element.classList.toggle('highlight', active);
    });
    const linkedLabels = Array.from(related)
        .filter(id => id !== node.id && byId.has(id))
        .map(id => byId.get(id).label);
    cardTitle.textContent = node.label;
    cardKind.textContent = node.kind;
    cardQuote.textContent = node.quote || 'Цитата отсутствует';
    cardLinks.textContent = linkedLabels.length ? 'Связи: ' + linkedLabels.join(', ') : 'Связей нет';
}

function applyGraphZoom() {
    const width = 1000 / graphZoom;
    const height = data.height / graphZoom;
    const x = (1000 - width) / 2;
    const y = (data.height - height) / 2;
    svg.setAttribute('viewBox', x + ' ' + y + ' ' + width + ' ' + height);
}

function filterGraph() {
    const query = graphSearch.value.trim().toLocaleLowerCase();
    let matches = 0;
    edgeGroup.querySelectorAll('.edge').forEach(element => element.classList.remove('highlight'));
    nodeGroup.querySelectorAll('.node').forEach(element => {
        const node = byId.get(element.dataset.nodeId);
        if (!node) return;
        const haystack = [node.label, node.path || '', (node.terms || []).join(' '), (node.names || []).join(' ')]
            .join(' ').toLocaleLowerCase();
        const active = !query || haystack.indexOf(query) !== -1;
        element.classList.toggle('dimmed', !active);
        element.classList.toggle('highlight', Boolean(query) && active);
        if (active) matches += 1;
    });
    graphCount.textContent = query ? 'Найдено узлов: ' + matches : 'Узлов: ' + data.nodes.length;
}

function bindGraph() {
    nodeGroup.querySelectorAll('.node').forEach(element => {
        const node = byId.get(element.dataset.nodeId);
        element.addEventListener('click', () => selectNode(node));
        element.addEventListener('keydown', event => {
            if (event.key === 'Enter' || event.key === ' ') {
                event.preventDefault();
                selectNode(node);
            }
        });
    });
}

function renderGraph() {
    edgeGroup.textContent = '';
    nodeGroup.textContent = '';
    graphCount.textContent = 'Узлов: ' + data.nodes.length;
    if (!data.nodes.length) {
        const empty = makeSvg('text');
        empty.setAttribute('x', '30');
        empty.setAttribute('y', '50');
        empty.setAttribute('class', 'empty');
        empty.textContent = 'No documents';
        nodeGroup.appendChild(empty);
        return;
    }
    data.edges.forEach(edge => {
        const source = byId.get(edge.source);
        const target = byId.get(edge.target);
        if (!source || !target) return;
        const line = makeSvg('line');
        line.setAttribute('x1', source.x);
        line.setAttribute('y1', source.y);
        line.setAttribute('x2', target.x);
        line.setAttribute('y2', target.y);
        line.setAttribute('class', 'edge ' + edge.type);
        line.dataset.source = edge.source;
        line.dataset.target = edge.target;
        edgeGroup.appendChild(line);
    });
    data.nodes.forEach(node => {
        const group = makeSvg('g');
        group.setAttribute('class', 'node ' + node.kind);
        group.setAttribute('data-node-id', node.id);
        group.setAttribute('transform', 'translate(' + node.x + ' ' + node.y + ')');
        group.setAttribute('tabindex', '0');
        group.setAttribute('role', 'button');
        const circle = makeSvg('circle');
        circle.setAttribute('r', node.kind === 'document' ? '22' : '16');
        const label = makeSvg('text');
        label.setAttribute('y', '36');
        label.setAttribute('text-anchor', 'middle');
        label.textContent = shortLabel(node.label);
        const title = makeSvg('title');
        title.textContent = node.quote || node.label;
        group.appendChild(circle);
        group.appendChild(label);
        group.appendChild(title);
        nodeGroup.appendChild(group);
    });
    bindGraph();
}

function activateTab(name) {
    document.querySelectorAll('[data-tab]').forEach(tab => {
        const active = tab.dataset.tab === name;
        tab.classList.toggle('active', active);
        tab.setAttribute('aria-selected', active ? 'true' : 'false');
    });
    document.querySelectorAll('[data-panel]').forEach(panel => {
        panel.hidden = panel.dataset.panel !== name;
    });
    if (name === 'timeline') renderTimeline();
}

function appendTimelineRow(label, documents) {
    const row = document.createElement('div');
    row.className = 'timeline-row';
    const year = document.createElement('div');
    year.className = 'timeline-year';
    year.textContent = label;
    const items = document.createElement('div');
    items.className = 'timeline-items';
    documents.forEach(documentData => {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'timeline-card';
        const title = document.createElement('strong');
        title.textContent = documentData.label;
        const meta = document.createElement('span');
        meta.textContent = (documentData.category || '') + ' ' + (documentData.period || '');
        button.appendChild(title);
        button.appendChild(meta);
        button.addEventListener('click', () => {
            activateTab('graph');
            selectNode(documentData);
        });
        items.appendChild(button);
    });
    row.appendChild(year);
    row.appendChild(items);
    timeline.appendChild(row);
}

function renderTimeline() {
    const from = fromInput.value.trim() === '' ? null : Number(fromInput.value);
    const to = toInput.value.trim() === '' ? null : Number(toInput.value);
    const category = categoryFilter.value;
    const periodQuery = periodInput.value.trim().toLocaleLowerCase();
    const query = searchInput.value.trim().toLocaleLowerCase();
    const filtered = data.documents.filter(documentData => {
        const hasYears = Number.isFinite(documentData.yearStart) && Number.isFinite(documentData.yearEnd);
        if ((from !== null || to !== null) && !hasYears) return false;
        if (hasYears && from !== null && documentData.yearEnd < from) return false;
        if (hasYears && to !== null && documentData.yearStart > to) return false;
        if (category === 'period' && !documentData.period) return false;
        if (category === 'category' && !documentData.category) return false;
        if (!['all', 'period', 'category'].includes(category) && documentData.category !== category) return false;
        if (periodQuery && !(documentData.period || '').toLocaleLowerCase().includes(periodQuery)) return false;
        if (query && !(documentData.search || '').toLocaleLowerCase().includes(query)) return false;
        return true;
    });
    filtered.sort((first, second) => {
        const firstYear = Number.isFinite(first.yearStart) ? first.yearStart : Infinity;
        const secondYear = Number.isFinite(second.yearStart) ? second.yearStart : Infinity;
        return firstYear - secondYear || first.label.localeCompare(second.label);
    });
    timelineCount.textContent = 'Найдено документов: ' + filtered.length;
    timeline.textContent = '';
    const byPeriod = new Map();
    filtered.forEach(documentData => {
        const labels = documentData.timelineLabels && documentData.timelineLabels.length
            ? documentData.timelineLabels
            : (documentData.years || []);
        labels.forEach(label => {
            const key = String(label);
            if (!byPeriod.has(key)) byPeriod.set(key, []);
            byPeriod.get(key).push(documentData);
        });
    });
    Array.from(byPeriod.keys()).sort((first, second) => {
        const firstYear = parseInt(first, 10);
        const secondYear = parseInt(second, 10);
        const firstSort = Number.isNaN(firstYear) ? Infinity : firstYear;
        const secondSort = Number.isNaN(secondYear) ? Infinity : secondYear;
        return firstSort - secondSort || first.localeCompare(second);
    }).forEach(period => {
        appendTimelineRow(period, byPeriod.get(period));
    });
    const undated = filtered.filter(documentData => !documentData.years || !documentData.years.length);
    if (undated.length) appendTimelineRow('Без даты', undated);
    if (!timeline.children.length) {
        const empty = document.createElement('div');
        empty.className = 'timeline-empty';
        empty.textContent = 'Нет документов, подходящих под фильтры.';
        timeline.appendChild(empty);
    }
}

document.querySelectorAll('[data-tab]').forEach(tab => {
    tab.addEventListener('click', () => activateTab(tab.dataset.tab));
});
[fromInput, toInput, periodInput, searchInput].forEach(input => {
    input.addEventListener('input', renderTimeline);
});
categoryFilter.addEventListener('change', renderTimeline);
graphSearch.addEventListener('input', filterGraph);
document.getElementById('graph-zoom-in').addEventListener('click', () => {
    graphZoom = Math.min(3, graphZoom * 1.25);
    applyGraphZoom();
});
document.getElementById('graph-zoom-out').addEventListener('click', () => {
    graphZoom = Math.max(0.5, graphZoom / 1.25);
    applyGraphZoom();
});
document.getElementById('graph-fit').addEventListener('click', () => {
    graphZoom = 1;
    graphSearch.value = '';
    applyGraphZoom();
    filterGraph();
});
if (data.years.length) {
    fromInput.min = data.years[0];
    toInput.min = data.years[0];
    fromInput.max = data.years[data.years.length - 1];
    toInput.max = data.years[data.years.length - 1];
}
renderGraph();
filterGraph();
renderTimeline();
})();
</script>
</body>
</html>
"""


def _category_options(categories: Iterable[str]) -> str:
    options = [
        '<option value="all">Все категории</option>',
        '<option value="period">period</option>',
        '<option value="category">category</option>',
    ]
    for category in categories:
        value = html.escape(category, quote=True)
        options.append(f'<option value="{value}">{html.escape(category)}</option>')
    return "".join(options)


def export_html(db_path=None, output_path="report.html") -> Path:
    """Export the current database to one autonomous UTF-8 HTML file."""

    init_db(db_path)
    documents = _load_export_documents(db_path)
    data = _safe_data(_build_graph(documents))
    static_svg = _static_svg(data)
    category_options = _category_options(data["categories"])
    report = _HTML_TEMPLATE.replace("__STATIC_SVG__", static_svg)
    report = report.replace("__CATEGORY_OPTIONS__", category_options)
    report = report.replace("__DATA_JSON__", _json_script(data))

    # Fail closed if dynamic source text ever introduces a network reference.
    if re.search(r"https?://", report, re.IGNORECASE):
        raise ValueError("External URL found in generated HTML")
    if re.search(r"\bfetch\b|xmlhttprequest", report, re.IGNORECASE):
        raise ValueError("Network API reference found in generated HTML")

    destination = Path(output_path).expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(report, encoding="utf-8")
    return destination


def generate_html(output_path="report.html", db_path=None) -> Path:
    """Alias with output-first arguments for convenient interactive use."""

    return export_html(db_path=db_path, output_path=output_path)


def export_report(db_path=None, output_path="report.html") -> Path:
    return export_html(db_path=db_path, output_path=output_path)
