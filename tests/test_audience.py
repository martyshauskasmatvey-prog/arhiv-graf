"""Audience-focused smoke tests for demo, report controls and quiz stats."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from quiz import record_answer  # noqa: E402


class TestAudience(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)
        self.db_path = self.root / "audience.db"
        self.env = os.environ.copy()
        self.env["ARHIV_GRAF_DB"] = str(self.db_path)
        self.env["PYTHONIOENCODING"] = "utf-8"

    def tearDown(self) -> None:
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

    def test_demo_is_safe_and_contains_audience_controls(self) -> None:
        report = self.root / "demo.html"
        result = self.run_cli("demo", str(report))
        self.assertIn("documents: 4", result.stdout)
        self.assertTrue(report.exists())
        self.assertFalse(self.db_path.exists())

        text = report.read_text(encoding="utf-8")
        for marker in (
            "graph-search",
            "graph-zoom-in",
            "graph-zoom-out",
            "graph-fit",
            "graph-legend",
            "timeline-count",
        ):
            self.assertIn(marker, text)
        self.assertIsNone(re.search(r"https?://", text, re.IGNORECASE))
        match = re.search(
            r'<script id="archive-data" type="application/json">(.*?)</script>',
            text,
            re.DOTALL,
        )
        self.assertIsNotNone(match)
        data = json.loads(match.group(1))
        self.assertEqual(len(data["documents"]), 4)
        labels = {node["label"] for node in data["nodes"]}
        self.assertIn("Общее событие", labels)
        self.assertIn("Позднее событие", labels)
        self.assertIn("гражданское право", labels)
        self.assertNotIn("Common Event", labels)
        wiki_node = next(node for node in data["nodes"] if node["label"] == "Позднее событие")
        self.assertIn("Учебная цитата", wiki_node["quote"])
        for forbidden in ("tags:", "names:", "---", "[["):
            self.assertNotIn(forbidden, wiki_node["quote"])
        for document in data["documents"]:
            self.assertNotIn("tags:", document["quote"])
            self.assertNotIn("names:", document["quote"])
        range_document = next(
            document for document in data["documents"]
            if document["dates"] == ["1941-1945"]
        )
        self.assertEqual(range_document["timelineLabels"], ["1941-1945"])
        entity_columns = {}
        for node in data["nodes"]:
            if node["kind"] != "document":
                entity_columns.setdefault(node["kind"], set()).add(node["x"])
        for columns in entity_columns.values():
            self.assertEqual(len(columns), 1)

    def test_quiz_stats_command(self) -> None:
        record_answer("Shared Event", "wikilink", True, self.db_path)
        record_answer("Shared Event", "wikilink", False, self.db_path)
        result = self.run_cli("quiz-stats")
        self.assertIn("Shared Event", result.stdout)
        self.assertIn("1/2", result.stdout)


if __name__ == "__main__":
    unittest.main()
