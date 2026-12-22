import shutil

import pytest
import zipfile
from xml.sax.saxutils import escape
from pathlib import Path

from backend.config import Settings
from backend.storage import SessionStore


def test_uploaded_documents_extract_docx_and_do_not_pretruncate():
    tmp_path = Path(".test-tmp/storage-extraction").resolve()
    if tmp_path.exists():
        shutil.rmtree(tmp_path, ignore_errors=True)

    try:
        source_dir = tmp_path / "storage" / "uploads" / "docx-session"
        source_dir.mkdir(parents=True)
        docx_path = source_dir / "management_report.docx"

        text = "Revenue concentration risk in the enterprise customer base.\nTail marker: " + ("working capital detail " * 2500)
        with zipfile.ZipFile(docx_path, "w") as package:
            package.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>' + escape(text) + '</w:t></w:r></w:p></w:body></w:document>')

        settings = Settings(
            due_diligence_provider="mock",
            rag_storage_dir=tmp_path / "rag",
            session_store=tmp_path / "sessions.json",
            local_storage_dir=tmp_path / "storage",
            local_embedding_provider="local-hashing",
        )
        store = SessionStore(settings)
        session = store.get_or_create("docx-session")
        session["uploaded_files"].append(
            {
                "file_id": "docx-1",
                "filename": docx_path.name,
                "display_name": docx_path.name,
                "relative_path": "reports/management_report.docx",
                "path": str(docx_path),
                "size": docx_path.stat().st_size,
                "status": "stored",
            }
        )
        store.save()

        docs = store.documents("docx-session")

        assert docs[0]["file_name"] == "reports/management_report.docx"
        assert "Revenue concentration risk" in docs[0]["text"]
        assert len(docs[0]["text"]) > 24000
        assert "working capital detail" in docs[0]["text"]
    finally:
        shutil.rmtree(tmp_path, ignore_errors=True)


@pytest.mark.asyncio
async def test_rejected_batch_rolls_back_earlier_upload(tmp_path):
    from io import BytesIO
    from fastapi import UploadFile

    store = SessionStore(Settings(local_storage_dir=tmp_path, session_store=tmp_path / "sessions.json"))
    files = [UploadFile(BytesIO(b"terms"), filename="memo.txt"), UploadFile(BytesIO(b"bad"), filename="bad.exe")]
    with pytest.raises(ValueError, match="Unsupported upload type"):
        await store.save_uploads("case", files)
    assert not list((tmp_path / "uploads" / "case").iterdir())
    assert store.uploaded_files("case") == []


@pytest.mark.asyncio
async def test_document_lookup_uses_the_full_relative_path(tmp_path):
    from io import BytesIO
    from fastapi import UploadFile

    store = SessionStore(Settings(local_storage_dir=tmp_path, session_store=tmp_path / "sessions.json"))
    files = [UploadFile(BytesIO(data), filename="memo.txt") for data in (b"first", b"second")]
    await store.save_uploads("case", files, ["a/memo.txt", "b/memo.txt"])
    assert store.resolve_file("case", "b/memo.txt").read_bytes() == b"second"
    assert store.resolve_file("case", "missing/memo.txt") is None
    assert store.resolve_file("case", "memo.txt") is None


@pytest.mark.asyncio
async def test_cached_extraction_keeps_the_format_in_its_identity(tmp_path):
    from io import BytesIO
    from fastapi import UploadFile

    store = SessionStore(Settings(local_storage_dir=tmp_path, session_store=tmp_path / "sessions.json"))
    await store.save_uploads("case", [UploadFile(BytesIO(b"a,b"), filename=name) for name in ("memo.txt", "memo.csv")])
    assert [doc["text"] for doc in store.documents("case")] == ["a,b", "a | b"]


def test_docx_extraction_keeps_tabs_and_line_breaks(tmp_path):
    from backend.document_extractors import extract_text

    path = tmp_path / "contract.docx"
    with zipfile.ZipFile(path, "w") as package:
        package.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body>\n<w:p><w:r><w:t>Q1</w:t><w:tab/><w:t>USD 12</w:t>'
            '<w:br/><w:t>Q2</w:t><w:tab/><w:t>USD 17</w:t>'
            '<w:cr/><w:t>Provisional</w:t></w:r></w:p>\n</w:body></w:document>',
        )

    assert extract_text(path) == "Q1\tUSD 12\nQ2\tUSD 17\nProvisional"


def test_empty_workbook_is_an_extraction_failure(tmp_path):
    from openpyxl import Workbook
    from backend.document_extractors import ExtractionError, extract_segments

    path = tmp_path / "ledger.xlsx"
    book = Workbook()
    book.active.cell(2, 2).number_format = "0.00"
    book.save(path)

    with pytest.raises(ExtractionError, match="Document has no extractable text"):
        extract_segments(path)


def test_workbook_skips_empty_sheets_but_keeps_zero_and_column_positions(tmp_path):
    from openpyxl import Workbook
    from backend.document_extractors import extract_segments

    path = tmp_path / "ledger.xlsx"
    book = Workbook()
    book.active.title = "Unused"
    book.create_sheet("Actuals").append(["", 0, None, "USD"])
    book.save(path)

    assert extract_segments(path) == [{"text": " | 0 |  | USD", "sheet": "Actuals", "page": None}]
