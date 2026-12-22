"""Isolated tests for autonomous HTML export and the offline quiz."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from export_html import export_html  # noqa: E402
from importer import import_directory  # noqa: E402
from quiz import generate_questions, get_quiz_stats, run_quiz  # noqa: E402


class TestStage3And4(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.temp_root = Path(self.temporary_directory.name)
        self.notes_dir = self.temp_root / "notes"
        self.notes_dir.mkdir()
        self.db_path = self.temp_root / "stage3_4.db"
        self.source_hashes = {}
        self.env = os.environ.copy()
        self.env["ARHIV_GRAF_DB"] = str(self.db_path)
        self.env["PYTHONIOENCODING"] = "utf-8"

    def tearDown(self) -> None:
        # All export/quiz helpers close their connections before this cleanup.
        self.temporary_directory.cleanup()

    def run_cli(self, *arguments: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(ROOT / "cli.py"), *arguments],
            cwd=str(ROOT),
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )

    def add_note(
        self,
        filename: str,
        title: str,
        date: str,
        tags=(),
        names=(),
        links=(),
        category: str = "history",
        citation: str = "Local source citation.",
    ) -> Path:
        path = self.notes_dir / filename
        link_text = "\n".join(f"[[{link}]]" for link in links)
        content = (
            "---\n"
            f'title: "{title}"\n'
            f"date: {date}\n"
            f"category: {category}\n"
            f"tags: [{', '.join(tags)}]\n"
            f"names: [{', '.join(names)}]\n"
            "---\n"
            f"# {title}\n"
            f"{link_text}\n"
            f"{citation}\n"
        )
        path.write_bytes(content.encode("utf-8"))
        self.source_hashes[path] = hashlib.sha256(path.read_bytes()).hexdigest()
        return path

    def import_notes(self) -> None:
        import_directory(self.notes_dir, self.db_path)
        self.assert_sources_unchanged()

    def assert_sources_unchanged(self) -> None:
        for path, expected_hash in self.source_hashes.items():
            self.assertEqual(
                hashlib.sha256(path.read_bytes()).hexdigest(), expected_hash
            )

    def path(self, filename: str) -> str:
        return str((self.notes_dir / filename).resolve())

    def make_linked_notes(self) -> None:
        self.add_note(
            "a.md",
            "Alpha Source",
            "1812",
            ["common", "history"],
            ["Alpha Person"],
            ["Common Event"],
            citation="Alpha citation about the shared event.",
        )
        self.add_note(
            "b.md",
            "Beta Source",
            "1815",
            ["common", "law"],
            ["Beta Person"],
            ["Common Event"],
            category="law",
            citation="Beta citation about the shared event.",
        )

    def test_html_is_autonomous_with_graph_and_timeline(self) -> None:
        self.make_linked_notes()
        self.import_notes()
        report = self.temp_root / "report.html"
        returned = export_html(db_path=self.db_path, output_path=report)
        self.assertEqual(returned, report.resolve())
        text = report.read_text(encoding="utf-8")

        parser = HTMLParser()
        parser.feed(text)
        parser.close()
        for marker in (
            "<!doctype html>",
            '<svg id="graph-svg"',
            'id="graph-nodes"',
            'id="timeline"',
            'id="archive-data"',
            "<style>",
            "<script>",
            'class="node document"',
        ):
            self.assertIn(marker, text)
        self.assertIsNone(re.search(r"https?://", text, re.IGNORECASE))
        self.assertIsNone(re.search(r"\bfetch\b|xmlhttprequest", text, re.IGNORECASE))

        match = re.search(
            r'<script id="archive-data" type="application/json">(.*?)</script>',
            text,
            re.DOTALL,
        )
        self.assertIsNotNone(match)
        data = json.loads(match.group(1))
        self.assertIn("nodes", data)
        self.assertIn("edges", data)
        self.assertIn("documents", data)
        self.assertEqual(len(data["documents"]), 2)
        self.assertTrue(
            {"document", "date", "wikilink", "tag"}.issubset(
                {node["kind"] for node in data["nodes"]}
            )
        )
        self.assertEqual(data["years"], [1812, 1815])
        self.assertEqual(set(data["categories"]), {"history", "law"})
        self.assert_sources_unchanged()

        cli_report = self.temp_root / "cli-report.html"
        result = self.run_cli("export", str(cli_report))
        self.assertTrue(cli_report.exists())
        self.assertIn("HTML exported", result.stdout)

    def test_quiz_generates_questions_and_records_stats(self) -> None:
        self.make_linked_notes()
        self.import_notes()
        questions = generate_questions(self.db_path, limit=1)
        self.assertEqual(len(questions), 1)
        question = questions[0]
        self.assertEqual(question["kind"], "year")
        self.assertEqual(question["entity_type"], "wikilink")
        self.assertEqual(
            set(question["source_paths"]),
            {self.path("a.md"), self.path("b.md")},
        )

        output = []

        def forbidden_input(_prompt):
            self.fail("dry-run must not request input")

        run_quiz(
            self.db_path,
            limit=1,
            dry_run=True,
            input_func=forbidden_input,
            output_func=output.append,
        )
        self.assertTrue(any("Dry-run" in line for line in output))
        self.assertEqual(get_quiz_stats(self.db_path), [])

        run_quiz(
            self.db_path,
            limit=1,
            input_func=lambda _prompt: question["answer"],
            output_func=lambda _line: None,
        )
        stats = get_quiz_stats(self.db_path)
        self.assertEqual(len(stats), 1)
        self.assertEqual(stats[0]["entity"], question["entity"])
        self.assertEqual(stats[0]["entity_type"], question["entity_type"])
        self.assertEqual((stats[0]["correct"], stats[0]["total"]), (1, 1))

        run_quiz(
            self.db_path,
            limit=1,
            input_func=lambda _prompt: "wrong",
            output_func=lambda _line: None,
        )
        stats = get_quiz_stats(self.db_path)
        self.assertEqual((stats[0]["correct"], stats[0]["total"]), (1, 2))

        cli_result = self.run_cli("quiz", "--limit", "1", "--dry-run")
        self.assertIn("Dry-run", cli_result.stdout)
        self.assertEqual(get_quiz_stats(self.db_path)[0]["total"], 2)
        self.assert_sources_unchanged()

    def test_conflict_pairs_are_prioritized(self) -> None:
        self.add_note(
            "conflict_a.md",
            "Alpha Conflict",
            "1812",
            ["one"],
            links=["Conflict Event"],
        )
        self.add_note(
            "conflict_b.md",
            "Beta Conflict",
            "1815",
            ["two"],
            links=["Conflict Event"],
            category="law",
        )
        self.add_note(
            "regular_a.md", "Gamma Regular", "1900", ["shared"]
        )
        self.add_note(
            "regular_b.md", "Delta Regular", "1901", ["shared"], category="law"
        )
        self.import_notes()

        questions = generate_questions(self.db_path, limit=2)
        self.assertEqual(len(questions), 2)
        self.assertEqual(
            set(questions[0]["source_paths"]),
            {self.path("conflict_a.md"), self.path("conflict_b.md")},
        )
        self.assertEqual(questions[0]["kind"], "year")


if __name__ == "__main__":
    unittest.main()
