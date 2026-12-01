"""Read refresh timestamps written by earlier versions for compatibility."""

import json
from datetime import datetime
from pathlib import Path


def valid_refresh_time(value: object) -> bool:
    try:
        return (
            isinstance(value, str) and datetime.fromisoformat(value).tzinfo is not None
        )
    except ValueError:
        return False


class RefreshTimeStore:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> str | None:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
            timestamp = value.get("refreshed_at") if isinstance(value, dict) else None
            return timestamp if valid_refresh_time(timestamp) else None
        except (OSError, ValueError, UnicodeDecodeError):
            return None
