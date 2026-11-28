"""The builder can prepare and attach a PDF without uploading its bytes twice."""
from io import BytesIO

import fitz
import pytest
from flask import g

from app.routes import teacher
from app.services import pdf_parser, pdf_service


def _pdf():
    with fitz.open() as document:
        page = document.new_page(width=300, height=420)
        page.insert_text((20, 40), "1. Read this passage before answering.")
        raster = page.get_pixmap()
        scanned = document.new_page(width=420, height=300)
        scanned.insert_image(scanned.rect, pixmap=raster)
        return document.tobytes()


def test_pymupdf_fallback_counts_text_and_scan_pages():
    result = pdf_parser._fallback_fitz(_pdf())
    assert result["page_count"] == 2
    assert "Read this passage" in result["pages"][0]


def _actor(school="school-a"):
    g.user_id = "teacher-a"
    g.user_role = "guru"
    g.user_school_id = school


def test_preview_retries_the_uploaded_source_and_attaches_every_page(app, monkeypatch, tmp_path):
    monkeypatch.setattr(app, "static_folder", str(tmp_path))
    with app.test_request_context(method="POST", data={"pdf": (BytesIO(_pdf()), "paper.pdf")}):
        _actor()
        uploaded = teacher.exam_parse_pdf.__wrapped__().get_json()
        token = uploaded["pdf_token"]

    with app.test_request_context(method="POST", data={"pdf_token": token}):
        _actor("school-b")
        _, status = teacher.render_uploaded_pdf.__wrapped__()
        assert status == 422

    with app.test_request_context(method="POST", data={"pdf_token": token}):
        _actor()
        with monkeypatch.context() as patch:
            def fail_once(*args):
                raise OSError("renderer temporarily unavailable")

            patch.setattr(pdf_service, "upload_pdf", fail_once)
            _, status = teacher.render_uploaded_pdf.__wrapped__()
            assert status == 503
        prepared = teacher.render_uploaded_pdf.__wrapped__().get_json()

    with app.test_request_context(method="POST"):
        _actor()
        with pytest.raises(ValueError, match="belum siap"):
            teacher._builder_pdf_fields({"pdf_upload_token": token})
        form = {"pdf_upload_token": token, "pdf_render_receipt": prepared["pdf_receipt"]}
        fields = teacher._builder_pdf_fields(form)
        assert fields["pdf_page_urls"] == prepared["page_urls"]
        assert len(fields["pdf_page_urls"]) == 2
        for url in fields["pdf_page_urls"]:
            path = pdf_service.local_path_for_url(url)
            with fitz.open(path) as image:
                assert image.page_count == 1
        second = tmp_path / fields["pdf_page_urls"][1].removeprefix("/static/")
        second.unlink()
        with pytest.raises(ValueError, match="belum lengkap"):
            teacher._builder_pdf_fields(form)
