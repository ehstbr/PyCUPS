from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path


PREFERENCES_SCHEMA_VERSION = 1


def default_preferences_path() -> Path:
    configured = os.environ.get("XDG_CONFIG_HOME", "").strip()
    root = Path(configured).expanduser() if configured else Path.home() / ".config"
    if not root.is_absolute():
        root = Path.home() / ".config"
    return root / "pycups" / "preferences.json"


@dataclass(frozen=True, slots=True)
class AppPreferences:
    auto_convert_postscript: bool = False


class AppPreferencesStore:
    """Persist local, unprivileged application preferences atomically."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or default_preferences_path()

    def load(self) -> AppPreferences:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return AppPreferences()
        if not isinstance(payload, dict):
            return AppPreferences()
        if payload.get("schema_version") != PREFERENCES_SCHEMA_VERSION:
            return AppPreferences()
        return AppPreferences(
            auto_convert_postscript=payload.get("auto_convert_postscript") is True,
        )

    def set_auto_convert_postscript(self, enabled: bool) -> AppPreferences:
        preferences = AppPreferences(auto_convert_postscript=bool(enabled))
        self._write(preferences)
        return preferences

    def _write(self, preferences: AppPreferences) -> None:
        directory = self.path.parent
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        payload = {
            "schema_version": PREFERENCES_SCHEMA_VERSION,
            "auto_convert_postscript": preferences.auto_convert_postscript,
        }
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{self.path.name}.",
            dir=directory,
        )
        temporary_path = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                json.dump(payload, output, ensure_ascii=False, separators=(",", ":"))
                output.write("\n")
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary_path, self.path)
            self.path.chmod(0o600)
        finally:
            try:
                temporary_path.unlink()
            except FileNotFoundError:
                pass
