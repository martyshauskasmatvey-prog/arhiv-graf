"""Isolated stage-1 tests: no vault files or project database are touched."""

from __future__ import annotations

import hashlib
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from importer import parse_md_file  # noqa: E402


SAMPLES = {
    "history_1812.md": """---
title: "Война 1812 года"
date: 1812
category: history
tags: [history, war]
names: [Alexander I, Napoleon Bonaparte]
---
# Война 1812 года
#date: 1812
[[law_1917]]
#history #war
""",
    "law_1917.md": """---
title: "Декрет о земле"
date: 1917
category: law
tags: [law, revolution]
names: [Lenin]
laws: [Декрет о земле]
---
# Декрет о земле
#date: 1917
[[history_1812]]
#law
""",
    "history_1941.md": """---
title: "Великая Отечественная война"
date: 1941-1945
category: history
tags: [history, war]
names: [Joseph Stalin]
---
# Великая Отечественная война
#date: 1941-1945
[[law_1962]]
#history
""",
    "law_1962.md": """---
title: "Гражданский кодекс"
date: 1962
category: law
tags: [law]
laws: [ГК РФ]
terms: [civil law]
---
# Гражданский кодекс
#date: 1962
[[history_1941]]
#law
""",
}


class TestStage1(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.temp_root = Path(self.temporary_directory.name)
        self.notes_dir = self.temp_root / "notes"
        self.notes_dir.mkdir()
        self.db_path = self.temp_root / "test.db"
        self.source_hashes = {}
        for name, content in SAMPLES.items():
            path = self.notes_dir / name
            path.write_bytes(content.encode("utf-8"))
            self.source_hashes[path] = hashlib.sha256(path.read_bytes()).hexdigest()
        self.env = os.environ.copy()
        self.env["ARHIV_GRAF_DB"] = str(self.db_path)
        # Child Python processes must emit UTF-8 when stdout is a pipe.
        self.env["PYTHONIOENCODING"] = "utf-8"
        self.run_cli("init")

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

    def import_notes(self) -> subprocess.CompletedProcess:
        return self.run_cli("import", str(self.notes_dir))

    def database_counts(self):
        connection = sqlite3.connect(str(self.db_path))
        try:
            return {
                table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("documents", "entities", "links")
            }
        finally:
            connection.close()

    def assert_sources_unchanged(self) -> None:
        for path, expected_hash in self.source_hashes.items():
            self.assertEqual(
                hashlib.sha256(path.read_bytes()).hexdigest(), expected_hash
            )

    def test_parser_extracts_metadata_and_entities(self) -> None:
        history = parse_md_file(self.notes_dir / "history_1812.md")
        self.assertEqual(history["title"], "Война 1812 года")
        self.assertEqual(history["hash"], self.source_hashes[self.notes_dir / "history_1812.md"])
        self.assertIn("1812", [item["label"] for item in history["dates"]])
        self.assertIn("history", history["tags"])
        self.assertIn("law_1917", history["links"])
        self.assertTrue(history["headings"])
        self.assertIn("date", {item["type"] for item in history["entities"]})
        self.assertIn("name", {item["type"] for item in history["entities"]})
        self.assertIn("term", {item["type"] for item in history["entities"]})

        law = parse_md_file(self.notes_dir / "law_1917.md")
        self.assertIn("legal_norm", {item["type"] for item in law["entities"]})
        self.assertEqual(parse_md_file(self.notes_dir / "history_1941.md")["date"], "1941-1945")

    def test_import_stats_and_incremental_reimport(self) -> None:
        self.import_notes()
        stats = self.run_cli("stats").stdout
        self.assertIn("Documents: 4", stats)
        first_counts = self.database_counts()
        self.assertEqual(first_counts["documents"], 4)
        self.assertGreater(first_counts["entities"], 0)
        self.assertGreater(first_counts["links"], 0)

        second_import = self.import_notes()
        self.assertIn("Imported: 0", second_import.stdout)
        self.assertIn("skipped: 4", second_import.stdout)
        self.assertEqual(self.database_counts(), first_counts)
        self.assert_sources_unchanged()

    def test_search_uses_snippet_highlighting(self) -> None:
        self.import_notes()
        result = self.run_cli("search", "Napoleon")
        self.assertIn("Война 1812 года", result.stdout)
        self.assertIn("[", result.stdout)
        self.assertIn("]", result.stdout)

    def test_changed_file_is_updated_without_duplicate_document(self) -> None:
        self.import_notes()
        changed_path = self.notes_dir / "history_1812.md"
        changed_path.write_bytes(changed_path.read_bytes() + b"\nAdditional note.\n")
        self.import_notes()
        self.assertEqual(self.database_counts()["documents"], 4)
        connection = sqlite3.connect(str(self.db_path))
        try:
            stored_hash = connection.execute(
                "SELECT content_hash FROM documents WHERE path = ?",
                (str(changed_path.resolve()),),
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(stored_hash, hashlib.sha256(changed_path.read_bytes()).hexdigest())

    def test_all_cli_operations_leave_sources_unchanged(self) -> None:
        self.import_notes()
        self.run_cli("search", "1812")
        self.run_cli("stats")
        self.assert_sources_unchanged()


if __name__ == "__main__":
    unittest.main()
