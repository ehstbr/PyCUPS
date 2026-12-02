from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from print_archive.core.preferences import AppPreferencesStore


class PreferencesTests(unittest.TestCase):
    def test_postscript_auto_conversion_defaults_to_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = AppPreferencesStore(Path(directory) / "preferences.json")

            self.assertFalse(store.load().auto_convert_postscript)

    def test_postscript_preference_is_saved_atomically_and_privately(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pycups" / "preferences.json"
            store = AppPreferencesStore(path)

            store.set_auto_convert_postscript(True)

            self.assertTrue(store.load().auto_convert_postscript)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertTrue(json.loads(path.read_text())["auto_convert_postscript"])

    def test_corrupt_or_incompatible_preferences_use_safe_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "preferences.json"
            path.write_text("not json", encoding="utf-8")
            self.assertFalse(
                AppPreferencesStore(path).load().auto_convert_postscript
            )

            path.write_text(
                json.dumps(
                    {
                        "schema_version": 99,
                        "auto_convert_postscript": True,
                    }
                ),
                encoding="utf-8",
            )
            self.assertFalse(
                AppPreferencesStore(path).load().auto_convert_postscript
            )


if __name__ == "__main__":
    unittest.main()
