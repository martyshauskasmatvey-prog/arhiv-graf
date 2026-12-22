"""Stage-2 tests using only temporary notes and a temporary SQLite database."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from crossref import build_card, find_conflicts  # noqa: E402


class TestStage2(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.temp_root = Path(self.temporary_directory.name)
        self.notes_dir = self.temp_root / "notes"
        self.notes_dir.mkdir()
        self.db_path = self.temp_root / "stage2.db"
        self.source_hashes = {}
        self.env = os.environ.copy()
        self.env["ARHIV_GRAF_DB"] = str(self.db_path)
        self.env["PYTHONIOENCODING"] = "utf-8"
        self.run_cli("init")

    def tearDown(self) -> None:
        # crossref functions close their connections before returning.  Thus
        # TemporaryDirectory can remove the DB on Windows without WinError 32.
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
        tags,
        names=(),
        links=(),
        category: str = "history",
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
        )
        path.write_bytes(content.encode("utf-8"))
        self.source_hashes[path] = hashlib.sha256(path.read_bytes()).hexdigest()
        return path

    def import_notes(self) -> None:
        self.run_cli("import", str(self.notes_dir))
        for path, expected_hash in self.source_hashes.items():
            self.assertEqual(
                hashlib.sha256(path.read_bytes()).hexdigest(), expected_hash
            )

    def path(self, filename: str) -> str:
        return str((self.notes_dir / filename).resolve())

    def test_card_by_shared_wikilink_tag_and_date(self) -> None:
        self.add_note(
            "history.md",
            "History Alpha",
            "1812",
            ["common", "history"],
            ["Alexander I"],
            ["Shared Event"],
        )
        self.add_note(
            "law.md",
            "Law Beta",
            "1815",
            ["common", "law"],
            ["Lenin"],
            ["Shared Event"],
            category="law",
        )
        self.import_notes()
        expected_paths = {self.path("history.md"), self.path("law.md")}

        for query in ("Shared Event", "#common"):
            card = build_card(query, self.db_path)
            self.assertEqual(
                {document["path"] for document in card["documents"]},
                expected_paths,
            )
            self.assertEqual(set(card["dates"]), {"1812", "1815"})
            self.assertIn("Alexander I", card["names"])
            self.assertIn("Lenin", card["names"])
            self.assertIn("common", card["terms"])

        date_card = build_card("1812", self.db_path)
        self.assertEqual(
            [document["path"] for document in date_card["documents"]],
            [self.path("history.md")],
        )
        self.assertIn(
            "Alexander I", date_card["documents"][0]["names"]
        )

        cli_card = self.run_cli("card", "Shared Event").stdout
        self.assertIn("History Alpha", cli_card)
        self.assertIn("Law Beta", cli_card)
        cli_tag_card = self.run_cli("card", "#common", "--type", "tag").stdout
        self.assertIn("History Alpha", cli_tag_card)
        self.assertIn("Law Beta", cli_tag_card)

    def test_conflicts_shared_wiki_and_same_date_exclusion(self) -> None:
        self.add_note(
            "a.md", "Alpha Event", "1812", ["history"], ["A"], ["Common Event"]
        )
        self.add_note(
            "b.md", "Beta Event", "1815", ["history"], ["B"], ["Common Event"]
        )
        self.add_note(
            "same_a.md",
            "Gamma Event",
            "1917",
            ["law"],
            ["C"],
            ["Same Event"],
            category="law",
        )
        self.add_note(
            "same_b.md",
            "Gamma Event",
            "1917",
            ["law"],
            ["D"],
            ["Same Event"],
            category="law",
        )
        self.import_notes()

        reports = find_conflicts(self.db_path)
        self.assertEqual(len(reports), 1)
        report = reports[0]
        self.assertEqual(set(report["paths"]), {self.path("a.md"), self.path("b.md")})
        dates_by_path = {
            document["path"]: document["dates"]
            for document in report["documents"]
        }
        self.assertEqual(dates_by_path[self.path("a.md")], ["1812"])
        self.assertEqual(dates_by_path[self.path("b.md")], ["1815"])
        self.assertNotIn(
            {self.path("same_a.md"), self.path("same_b.md")},
            [set(item["paths"]) for item in reports],
        )

        cli_output = self.run_cli("conflicts").stdout
        self.assertIn("Conflict", cli_output)
        self.assertIn("1812", cli_output)
        self.assertIn("1815", cli_output)

    def test_similar_title_conflict_and_same_date_exclusion(self) -> None:
        self.add_note("moscow_a.md", "Moscow Battle 1812", "1812", ["history"])
        self.add_note("moscow_b.md", "Moscow Battle 1815", "1815", ["history"])
        self.add_note("same_a.md", "Same Event 1917", "1917", ["law"], category="law")
        self.add_note("same_b.md", "Same Event 1917", "1917", ["law"], category="law")
        self.import_notes()

        reports = find_conflicts(self.db_path)
        self.assertEqual(len(reports), 1)
        self.assertEqual(
            set(reports[0]["paths"]),
            {self.path("moscow_a.md"), self.path("moscow_b.md")},
        )
        self.assertIn("similar_title", reports[0]["reasons"])

    def test_conflicts_command_reports_no_conflicts(self) -> None:
        self.add_note(
            "same_a.md", "Same Event", "1917", ["law"], links=["Same Event"], category="law"
        )
        self.add_note(
            "same_b.md", "Same Event", "1917", ["law"], links=["Same Event"], category="law"
        )
        self.import_notes()
        self.assertEqual(find_conflicts(self.db_path), [])
        output = self.run_cli("conflicts").stdout
        self.assertIn("No date conflicts found", output)


if __name__ == "__main__":
    unittest.main()
