from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pypdf import PdfReader, PdfWriter

from print_archive.core.documents import detect_mime, prepare_documents
from print_archive.core.postscript import (
    PostScriptConversionError,
    convert_postscript_job,
    convert_postscript_to_pdf,
)
from print_archive.core.temp_store import PrivateTempStore
from print_archive.models import PrintJob, RetrievedDocument


def sample_job(document_count: int = 1) -> PrintJob:
    return PrintJob(
        73,
        "PostScript job",
        "alice",
        "Office",
        "ipp://localhost/printers/Office",
        9,
        None,
        None,
        None,
        None,
        12,
        document_count,
        True,
        "application/postscript",
        {},
    )


class PostScriptTests(unittest.TestCase):
    def test_detects_postscript_magic_when_cups_declares_raw_data(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "spool.bin"
            path.write_bytes(b"%!PS-Adobe-3.0\n%%Pages: 1\n")

            self.assertEqual(
                detect_mime(path, "application/vnd.cups-raw"),
                "application/postscript",
            )

    def test_preparation_defers_postscript_conversion(self) -> None:
        with PrivateTempStore() as store:
            source = store.path("document.ps")
            source.write_bytes(b"%!PS-Adobe-3.0\nshowpage\n")
            document = RetrievedDocument(
                1,
                "document.ps",
                "application/postscript",
                source,
                None,
            )

            prepared = prepare_documents(sample_job(), (document,), store)

            self.assertEqual(prepared.preview_kind, "postscript")
            self.assertEqual(prepared.printable_path, source)
            self.assertEqual(prepared.export_path, source)
            self.assertIsNone(prepared.total_pages)

    @patch("print_archive.core.postscript.shutil.which", return_value="/usr/bin/gs")
    def test_conversion_uses_safe_noninteractive_ghostscript_flags(
        self,
        _which: object,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "document.ps"
            destination = root / "document.pdf"
            source.write_bytes(b"%!PS-Adobe-3.0\nshowpage\n")
            captured: list[str] = []

            def runner(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
                captured.extend(command)
                destination.write_bytes(b"%PDF-1.7\nconverted")
                return subprocess.CompletedProcess(command, 0, "", "")

            convert_postscript_to_pdf(source, destination, command_runner=runner)

            self.assertIn("-dSAFER", captured)
            self.assertIn("-dBATCH", captured)
            self.assertIn("-dNOPAUSE", captured)
            self.assertIn("-sDEVICE=pdfwrite", captured)
            self.assertNotIn("-dNOSAFER", captured)
            self.assertEqual(destination.stat().st_mode & 0o777, 0o600)

    @patch("print_archive.core.postscript.shutil.which", return_value=None)
    def test_missing_ghostscript_has_an_actionable_error(self, _which: object) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(PostScriptConversionError, "Ghostscript"):
                convert_postscript_to_pdf(root / "input.ps", root / "output.pdf")

    @patch("print_archive.core.postscript.shutil.which", return_value="/usr/bin/gs")
    def test_converted_job_keeps_original_for_export(self, _which: object) -> None:
        with PrivateTempStore() as store:
            source = store.path("document.ps")
            source.write_bytes(b"%!PS-Adobe-3.0\nshowpage\n")
            document = RetrievedDocument(
                1,
                "document.ps",
                "application/postscript",
                source,
                None,
            )
            prepared = prepare_documents(sample_job(), (document,), store)

            def runner(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
                output_argument = next(
                    item for item in command if item.startswith("-sOutputFile=")
                )
                destination = Path(output_argument.split("=", 1)[1])
                writer = PdfWriter()
                writer.add_blank_page(width=200, height=300)
                with destination.open("wb") as output:
                    writer.write(output)
                return subprocess.CompletedProcess(command, 0, "", "")

            converted = convert_postscript_job(
                prepared,
                store,
                command_runner=runner,
            )

            self.assertEqual(converted.preview_kind, "pdf")
            self.assertEqual(converted.total_pages, 1)
            self.assertEqual(converted.export_path, source)
            self.assertNotEqual(converted.printable_path, source)
            self.assertEqual(len(PdfReader(str(converted.printable_path)).pages), 1)


if __name__ == "__main__":
    unittest.main()
