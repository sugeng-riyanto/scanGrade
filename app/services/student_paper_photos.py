"""Private paper-photo views for a pupil's published results.

This is an opt-in staging preview, not the publication clock or deletion scheduler.
Do not use it as authorization to publish a date or erase an original.
"""
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import re

from flask import current_app
from PIL import Image, ImageOps

from app.services import paper_answer_images
from app.services.essay_exchange import mapping
from app.utils.exam_access import result_released


def preview_enabled(school_id):
    """Require both the staging feature toggle and an explicit school allowlist."""
    schools = current_app.config.get("STUDENT_PAPER_PHOTOS_PREVIEW_SCHOOLS", ())
    return (current_app.config.get("STUDENT_PAPER_PHOTOS_PREVIEW") is True
            and school_id is not None and isinstance(schools, (tuple, list, set, frozenset))
            and str(school_id) in schools)


@dataclass(frozen=True)
class ResultPhoto:
    asset_id: str
    question_number: int | None
    page_number: int


def _scoped_photos(submission, *, viewer_id, viewer_role, viewer_school_id):
    if not isinstance(submission, dict) or viewer_role != "murid":
        return
    if not viewer_id or str(submission.get("student_id") or "") != str(viewer_id):
        return
    if (submission.get("is_hidden") or not result_released(submission)
            or submission.get("status") not in {"graded", "published"}):
        return
    exam = submission.get("exam") or submission.get("exams")
    if not isinstance(exam, dict) or not viewer_school_id:
        return
    if str(exam.get("school_id") or "") != str(viewer_school_id):
        return
    exam_id, attempt_id = str(submission.get("exam_id") or ""), str(submission.get("id") or "")
    if not exam_id or not attempt_id or str(exam.get("id") or "") != exam_id:
        return
    feedback = mapping(submission.get("teacher_feedback"))
    indices = {paper_answer_images.PAPER_PACKET}
    try:
        total = min(300, max(0, int(exam.get("total_questions") or 0)))
    except (ValueError, TypeError, OverflowError):
        total = 0
    for group in mapping(feedback.get("paper_images")):
        if isinstance(group, str) and re.fullmatch(r"(?:0|[1-9][0-9]{0,2})", group):
            index = int(group)
            if index < total:
                indices.add(index)
    for index in sorted(indices):
        prefix = re.escape(f"paper-answers/{exam_id}/{attempt_id}/{index}/")
        pattern = re.compile(prefix + r"[a-f0-9]{32}\.(?:jpg|png|webp)")
        for page, entry in enumerate(paper_answer_images.records(feedback, index)[:paper_answer_images.MAX_IMAGES], 1):
            path = entry.get("path")
            if isinstance(path, str) and pattern.fullmatch(path):
                asset = sha256(path.encode("utf-8")).hexdigest()
                yield ResultPhoto(asset, index + 1 if index >= 0 else None, page), index, path


def available_photos(submission, **viewer):
    """Return presentation metadata only, with no paths, OCR or teacher ink."""
    return [photo for photo, _, _ in _scoped_photos(submission, **viewer)]


def find_photo(submission, asset_id, **viewer):
    if not re.fullmatch(r"[a-f0-9]{64}", asset_id):
        return None
    for photo, index, path in _scoped_photos(submission, **viewer):
        if photo.asset_id == asset_id:
            return index, path
    return None


def pupil_image(data):
    """Rebuild display pixels without camera GPS, EXIF or unrelated payloads."""
    with Image.open(BytesIO(data)) as source:
        if (source.format not in paper_answer_images.FORMATS
                or source.width * source.height > paper_answer_images.MAX_PIXELS
                or getattr(source, "n_frames", 1) != 1):
            raise ValueError("Unsupported result photo")
        image = ImageOps.exif_transpose(source)
        image.thumbnail((2600, 2600), Image.Resampling.LANCZOS)
        pixels = image.convert("RGBA")
        clean = Image.new("RGB", pixels.size, "white")
        clean.paste(pixels, mask=pixels.getchannel("A"))
        out = BytesIO()
        clean.save(out, format="JPEG", quality=93, optimize=False)
        out.seek(0)
        return out
