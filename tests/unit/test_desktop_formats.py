from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from recipeparser.io import formats

ROOT = Path(__file__).resolve().parents[2] / "recipeparser"


def test_desktop_kinds_are_epub_then_pdf():
    assert [k.id for k in formats.kinds_for("desktop")] == ["epub", "pdf"]


# Literal prose for people (§5.4). Opening another kind to the desktop must revisit each.
PINNED = {
    "__main__.py": ["is not an EPUB or PDF file.", "Specify one file (directory has multiple .epub/.pdf).",
                    "No .epub or .pdf file found in directory", "Path to an .epub or .pdf cookbook",
                    "Process all .epub and .pdf files found in DIR", "No .epub or .pdf files found in",
                    "epub (path to .epub or .pdf)"],
    "adapters/cli.py": ["Only .epub and .pdf are supported."],
    "adapters/gui.py": ["Cookbook (EPUB or PDF)", "Select cookbook (EPUB or PDF)", '"EPUB/PDF"',
                        "Please select a cookbook file (EPUB or PDF).", "Could not find an EPUB or PDF at:"],
}


@pytest.mark.parametrize("module, text", [(m, t) for m, ts in PINNED.items() for t in ts])
def test_desktop_wording_is_pinned(module, text):
    assert text in (ROOT / module).read_text(encoding="utf-8")


def test_gui_filter_is_built_from_the_desktop_kinds():
    assert '"*.epub;*.pdf"' not in (ROOT / "adapters/gui.py").read_text(encoding="utf-8")


def test_cli_pdf_has_no_model_client(tmp_path):
    from recipeparser.adapters.cli import run_cli_pipeline
    book = tmp_path / "scan.pdf"
    book.write_bytes(b"%PDF-1.4")
    with patch("recipeparser.io.formats.PdfReader") as pdf:
        pdf.return_value.read.return_value = []
        with pytest.raises(RuntimeError, match="no chunks"):
            run_cli_pipeline(str(book), str(tmp_path), client=MagicMock(), base_language="en")
    assert pdf.call_args.kwargs == {"client": None}
