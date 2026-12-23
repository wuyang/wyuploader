"""Remember what has been uploaded, so re-running a plan never uploads twice."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Dict


class State:
    """JSON file next to the plan: {"<video id>/<platform>": {...}}."""

    def __init__(self, path: Path):
        self.path = path
        self.data: Dict[str, Dict[str, Any]] = {}
        if path.exists():
            with open(path, encoding="utf-8") as f:
                self.data = json.load(f)

    def get(self, key: str) -> Dict[str, Any]:
        return self.data.setdefault(key, {})

    def update(self, key: str, **values: Any) -> None:
        self.get(key).update(values)
        self.save()

    def save(self) -> None:
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".state-", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)
