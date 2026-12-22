"""Command-line interface for Архив-Граф stages 1–4."""

from __future__ import annotations

import argparse
import sqlite3
from typing import Optional, Sequence

try:  # Support direct script execution and package-style test imports.
    from .crossref import build_card, find_conflicts
    from .db import connect, get_db_path, init_db
    from .demo import run_demo
    from .export_html import export_html
    from .importer import import_directory
    from .quiz import get_quiz_stats, run_quiz
except ImportError:  # pragma: no cover - used by ``python cli.py``
    from crossref import build_card, find_conflicts
    from db import connect, get_db_path, init_db
    from demo import run_demo
    from export_html import export_html
    from importer import import_directory
    from quiz import get_quiz_stats, run_quiz


def init_db_command(db_path=None) -> str:
    path = init_db(db_path)
    print(f"Database initialized: {path}")
    return str(path)


def search_query(query: str, db_path=None):
    """Return ``(path, title, highlighted_fragment)`` search results."""

    connection = connect(db_path)
    try:
        rows = connection.execute(
            """
            SELECT d.path, d.title,
                   snippet(documents_fts, 2, '[', ']', '…', 32) AS fragment
            FROM documents_fts
            JOIN documents AS d ON d.path = documents_fts.path
            WHERE documents_fts MATCH ?
            ORDER BY rank
            """,
            (query,),
        ).fetchall()
    finally:
        connection.close()

    for index, (path, title, fragment) in enumerate(rows, start=1):
        print(f"{index}. {title}")
        print(f"   {path}")
        print(f"   {fragment}")
    if not rows:
        print("No results found")
    return rows


def get_stats(db_path=None):
    connection = connect(db_path)
    try:
        stats = {
            "documents": connection.execute(
                "SELECT COUNT(*) FROM documents"
            ).fetchone()[0],
            "entities": connection.execute(
                "SELECT COUNT(*) FROM entities"
            ).fetchone()[0],
            "links": connection.execute("SELECT COUNT(*) FROM links").fetchone()[0],
        }
    finally:
        connection.close()
    print(f"Documents: {stats['documents']}")
    print(f"Entities: {stats['entities']}")
    print(f"Links: {stats['links']}")
    return stats


def card_command(value: str, db_path=None, entity_type=None):
    """Print and return a cross-reference card."""

    card = build_card(value, db_path, entity_type)
    if not card["documents"]:
        print(f"No entity found: {value}")
        return card

    types = ", ".join(card["types"]) or "unknown"
    print(f"Entity: {value} ({types})")
    print(f"Documents: {card['count']}")
    fields = (
        ("dates", "Dates"),
        ("names", "Names"),
        ("terms", "Terms"),
        ("legal_norms", "Legal norms"),
        ("wikilinks", "Wiki links"),
    )
    for document in card["documents"]:
        print(f"- {document['title']}")
        print(f"  Path: {document['path']}")
        for field, label in fields:
            if document[field]:
                print(f"  {label}: {', '.join(document[field])}")
    return card


def conflicts_command(db_path=None):
    """Print and return possible date conflicts."""

    reports = find_conflicts(db_path)
    if not reports:
        print("No date conflicts found")
        return reports

    for index, report in enumerate(reports, start=1):
        reasons = ", ".join(report["reasons"])
        print(f"{index}. Conflict ({reasons})")
        if report["entities"]:
            print(f"   Entity: {'; '.join(report['entities'])}")
        for document in report["documents"]:
            dates = ", ".join(document["dates"]) or "none"
            print(f"   {document['path']} | Dates: {dates}")
    return reports


def export_command(output_path, db_path=None):
    destination = export_html(db_path=db_path, output_path=output_path)
    print(f"HTML exported: {destination}")
    return destination


def quiz_command(limit: int = 5, db_path=None, dry_run: bool = False):
    return run_quiz(db_path=db_path, limit=limit, dry_run=dry_run)


def demo_command(output_path="demo_report.html"):
    result = run_demo(output_path)
    print(f"Demo report: {result['output_path']}; documents: {result['documents']}")
    return result


def quiz_stats_command(db_path=None):
    stats = get_quiz_stats(db_path)
    if not stats:
        print("No quiz answers yet")
        return stats
    for stat in stats:
        print(
            f"{stat['entity']} ({stat['entity_type']}): "
            f"{stat['correct']}/{stat['total']}"
        )
    return stats


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Arkhiv-Graf CLI")
    parser.add_argument(
        "--db",
        help="SQLite path (or set ARHIV_GRAF_DB; default: beside cli.py)",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("init", help="create or migrate the database")

    import_parser = subparsers.add_parser("import", help="import Markdown read-only")
    import_parser.add_argument("path", help="Markdown file or directory")

    search_parser = subparsers.add_parser("search", help="full-text search")
    search_parser.add_argument("query", help="FTS5 query")

    subparsers.add_parser("stats", help="show document/entity/link counts")

    card_parser = subparsers.add_parser("card", help="show a cross-reference card")
    card_parser.add_argument("value", help="entity value, #tag or [[wiki-link]]")
    card_parser.add_argument(
        "--type",
        dest="entity_type",
        choices=("date", "wikilink", "tag"),
        help="restrict the card to one entity kind",
    )

    subparsers.add_parser("conflicts", help="show possible date conflicts")

    export_parser = subparsers.add_parser("export", help="write an autonomous HTML report")
    export_parser.add_argument("path", help="destination HTML file")

    quiz_parser = subparsers.add_parser("quiz", help="run the source-comparison exam")
    quiz_parser.add_argument("--limit", type=int, default=5, help="maximum questions")
    quiz_parser.add_argument(
        "--dry-run", action="store_true", help="print questions without reading answers"
    )

    subparsers.add_parser("quiz-stats", help="show saved quiz answer statistics")

    demo_parser = subparsers.add_parser("demo", help="build a safe demo report")
    demo_parser.add_argument("path", nargs="?", default="demo_report.html")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        # Demo uses its own temporary database and must not touch the user's DB.
        if args.command != "demo":
            init_db(args.db)
        if args.command == "init":
            print(f"Database initialized: {get_db_path(args.db)}")
        elif args.command == "import":
            result = import_directory(args.path, args.db)
            print(
                f"Imported: {result['imported']}; "
                f"skipped: {result['skipped']}; total: {result['total']}"
            )
        elif args.command == "search":
            search_query(args.query, args.db)
        elif args.command == "stats":
            get_stats(args.db)
        elif args.command == "card":
            card_command(args.value, args.db, args.entity_type)
        elif args.command == "conflicts":
            conflicts_command(args.db)
        elif args.command == "export":
            export_command(args.path, args.db)
        elif args.command == "quiz":
            quiz_command(args.limit, args.db, args.dry_run)
        elif args.command == "quiz-stats":
            quiz_stats_command(args.db)
        elif args.command == "demo":
            demo_command(args.path)
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"error: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
