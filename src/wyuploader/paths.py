"""Where login secrets live."""
from __future__ import annotations

import os
from pathlib import Path

# src/wyuploader/paths.py -> project root is two levels above the package.
PROJECT_ROOT = Path(__file__).resolve().parents[2]


def secrets_dir() -> Path:
    """Folder holding client_secret.json, youtube_token.json and bilibili_cookies.json.

    Defaults to <project>/secrets; override with the WYUPLOADER_SECRETS env var.
    """
    d = Path(os.environ.get("WYUPLOADER_SECRETS", PROJECT_ROOT / "secrets")).expanduser()
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d
