from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path
import unittest

from print_archive.core.temp_store import PrivateTempStore


class TempStoreTests(unittest.TestCase):
    def test_startup_removes_crashed_session_and_preserves_active_session(self) -> None:
        with PrivateTempStore() as active:
            process = subprocess.run(
                [sys.executable, "-c",
                 "import os; from print_archive.core.temp_store import PrivateTempStore; "
                 "store = PrivateTempStore(); store.path('preview.pdf').write_bytes(b'pdf'); "
                 "print(store.root, flush=True); os._exit(1)"],
                env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
                capture_output=True, text=True, check=False, timeout=10,
            )
            self.assertEqual(process.returncode, 1, process.stderr)
            crashed = Path(process.stdout.strip())
            self.assertTrue((crashed / "preview.pdf").is_file())
            with PrivateTempStore():
                self.assertFalse(crashed.exists())
                self.assertTrue(active.root.is_dir())

    def test_private_store_is_removed(self) -> None:
        store = PrivateTempStore()
        root = store.root
        self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o700)
        store.path("secret.pdf").write_bytes(b"secret")

        store.cleanup()

        self.assertFalse(root.exists())
        store.cleanup()


if __name__ == "__main__":
    unittest.main()

