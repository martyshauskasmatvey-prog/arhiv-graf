"""Safe, self-contained demo for first-time users of Архив-Граф."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any, Dict

try:  # Support direct script execution and package-style imports.
    from .export_html import export_html
    from .importer import import_directory
except ImportError:  # pragma: no cover
    from export_html import export_html
    from importer import import_directory


SAMPLES = {
    "history_1812.md": """---
title: "Война 1812 года"
date: 1812
category: история
tags: [общее, история]
names: [Александр I]
---
# Война 1812 года
[[Общее событие]]
Учебная цитата об событиях 1812 года.
""",
    "law_1815.md": """---
title: "Декрет 1815 года"
date: 1815
category: право
tags: [общее, право]
names: [Ленин]
laws: [Декрет о земле]
---
# Декрет 1815 года
[[Общее событие]]
Учебная цитата о правовом акте 1815 года.
""",
    "history_1941.md": """---
title: "Великая Отечественная война"
date: 1941-1945
category: история
tags: [история, война]
names: [Иосиф Сталин]
---
# Великая Отечественная война
[[Позднее событие]]
Учебная цитата о военных событиях.
""",
    "law_1962.md": """---
title: "Гражданский кодекс"
date: 1962
category: право
tags: [право]
terms: [гражданское право]
laws: [ГК РФ]
---
# Гражданский кодекс
[[Позднее событие]]
Учебная цитата о норме права.
""",
}


def run_demo(output_path="demo_report.html") -> Dict[str, Any]:
    """Build a demo report in a temporary database, never in the user's DB."""

    destination = Path(output_path).expanduser().resolve()
    with tempfile.TemporaryDirectory(prefix="arhiv-graf-demo-") as temporary:
        root = Path(temporary)
        notes = root / "notes"
        notes.mkdir()
        for name, content in SAMPLES.items():
            (notes / name).write_bytes(content.encode("utf-8"))
        database = root / "demo.db"
        result = import_directory(notes, database)
        export_html(db_path=database, output_path=destination)
    return {
        "output_path": str(destination),
        "documents": result["total"],
    }
