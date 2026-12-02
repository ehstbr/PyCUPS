from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..models import PreparedJob
from ..util.i18n import _
from .documents import combine_pdfs, page_count
from .temp_store import PrivateTempStore


class PostScriptConversionError(RuntimeError):
    pass


CommandRunner = Callable[..., Any]


def convert_postscript_to_pdf(
    source: Path,
    destination: Path,
    *,
    command_runner: CommandRunner = subprocess.run,
    timeout: int = 120,
) -> Path:
    ghostscript = shutil.which("gs")
    if ghostscript is None:
        raise PostScriptConversionError(
            _("Install Ghostscript to convert and preview PostScript files.")
        )

    destination.unlink(missing_ok=True)
    command = [
        ghostscript,
        "-dSAFER",
        "-dBATCH",
        "-dNOPAUSE",
        "-dQUIET",
        "-sDEVICE=pdfwrite",
        "-dCompatibilityLevel=1.7",
        "-dAutoRotatePages=/None",
        f"-sOutputFile={destination}",
        "-f",
        str(source),
    ]
    try:
        completed = command_runner(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        destination.unlink(missing_ok=True)
        raise PostScriptConversionError(
            _("PostScript conversion took too long and was stopped.")
        ) from error
    except OSError as error:
        destination.unlink(missing_ok=True)
        raise PostScriptConversionError(str(error)) from error

    if completed.returncode != 0:
        destination.unlink(missing_ok=True)
        detail = (completed.stderr or completed.stdout or "").strip()
        raise PostScriptConversionError(
            detail or _("Ghostscript could not convert this PostScript document.")
        )
    if not destination.is_file() or destination.stat().st_size == 0:
        destination.unlink(missing_ok=True)
        raise PostScriptConversionError(
            _("Ghostscript did not create a readable PDF file.")
        )
    destination.chmod(0o600)
    return destination


def convert_postscript_job(
    prepared: PreparedJob,
    store: PrivateTempStore,
    *,
    command_runner: CommandRunner = subprocess.run,
) -> PreparedJob:
    if prepared.preview_kind == "pdf":
        return prepared
    if prepared.preview_kind != "postscript":
        raise PostScriptConversionError(
            _("This job does not contain a convertible PostScript document.")
        )

    conversion_id = uuid4().hex
    pdf_paths: list[Path] = []
    for document in prepared.documents:
        if document.is_pdf:
            pdf_paths.append(document.path)
            continue
        if not document.is_postscript:
            raise PostScriptConversionError(
                _("This job mixes PostScript with a format that cannot be combined for preview.")
            )
        destination = store.path(
            f"ps-{conversion_id}-{document.number}.pdf"
        )
        convert_postscript_to_pdf(
            document.path,
            destination,
            command_runner=command_runner,
        )
        pdf_paths.append(destination)

    if not pdf_paths:
        raise PostScriptConversionError(
            _("This job does not contain a convertible PostScript document.")
        )
    if len(pdf_paths) == 1:
        pdf_path = pdf_paths[0]
    else:
        pdf_path = store.path(f"ps-{conversion_id}-combined.pdf")
        combine_pdfs(pdf_paths, pdf_path)

    total_pages = page_count(pdf_path, "application/pdf")
    if not total_pages:
        raise PostScriptConversionError(
            _("The converted PDF does not contain any readable pages.")
        )
    return PreparedJob(
        prepared.job,
        prepared.documents,
        pdf_path,
        total_pages,
        "pdf",
    )
