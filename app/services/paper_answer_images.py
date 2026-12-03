"""Private answer-photo storage and best-effort OCR for teacher grading."""

from io import BytesIO
import re
from uuid import uuid4

from PIL import Image, ImageOps, UnidentifiedImageError

from app.services import exam_media

MAX_IMAGES = 6
MAX_BYTES = 4 * 1024 * 1024
MAX_PIXELS = 20_000_000
FORMATS = {"JPEG": ("jpg", "image/jpeg"), "PNG": ("png", "image/png"),
           "WEBP": ("webp", "image/webp")}


def _ocr(image, available, subject):
    import pytesseract

    preferred = "eng"
    name = (subject or "").casefold()
    for labels, language in (
        (("mandarin", "chinese", "中文"), "chi_sim"),
        (("arab", "عربي"), "ara"),
        (("indonesia",), "ind"),
    ):
        if language in available and any(label in name for label in labels):
            preferred = language
            break
    if preferred not in available:
        return ""
    image = ImageOps.exif_transpose(image).convert("L")
    image.thumbnail((1700, 1700))
    try:
        return pytesseract.image_to_string(image, lang=preferred, timeout=3).strip()[:12000]
    except (RuntimeError, OSError):
        return ""


def _read(file):
    raw = file.read(MAX_BYTES + 1)
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError("Foto harus berukuran maksimal 4 MB per halaman.")
    try:
        with Image.open(BytesIO(raw)) as image:
            if (image.format not in FORMATS or image.width * image.height > MAX_PIXELS
                    or getattr(image, "n_frames", 1) != 1):
                raise ValueError("Gunakan satu gambar JPEG, PNG, atau WebP hingga 20 megapiksel.")
            extension, content_type = FORMATS[image.format]
            return raw, extension, content_type, image.copy()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("File foto tidak dapat dibaca.") from exc


def _prefix(exam_id, attempt_id, index):
    return f"paper-answers/{exam_id}/{attempt_id}/{int(index)}/"


def records(feedback, index):
    from app.services.essay_exchange import mapping

    images = mapping(feedback.get("paper_images")).get(str(index))
    return [item for item in images if isinstance(item, dict)] if isinstance(images, list) else []


def store(supabase, exam, submission_id, index, files):
    import pytesseract

    if not 1 <= len(files) <= MAX_IMAGES:
        raise ValueError("Pilih 1–6 foto.")
    try:
        languages = set(pytesseract.get_languages())
    except (RuntimeError, OSError):
        languages = set()
    prepared = []
    for file in files:
        raw, extension, content_type, image = _read(file)
        prepared.append((raw, extension, content_type, _ocr(image, languages, exam.get("subject"))))
    exam_media.ensure_bucket(supabase)
    bucket = supabase.storage.from_(exam_media.MEDIA_BUCKET)
    prefix = _prefix(exam["id"], submission_id, index)
    saved = []
    try:
        for raw, extension, content_type, transcript in prepared:
            path = prefix + uuid4().hex + "." + extension
            bucket.upload(path, raw, {"content-type": content_type})
            saved.append({"path": path, "transcript": transcript})
    except Exception:
        discard(supabase, saved)
        raise
    return saved


def discard(supabase, images):
    from flask import current_app

    if images:
        try:
            supabase.storage.from_(exam_media.MEDIA_BUCKET).remove([image["path"] for image in images])
        except Exception:
            current_app.logger.exception("Could not clean up detached paper images")


def attachments(supabase, exam_id, submission_id, index, images):
    prefix = _prefix(exam_id, submission_id, index)
    bucket = supabase.storage.from_(exam_media.MEDIA_BUCKET)
    for position, item in enumerate(images, start=1):
        path = str(item.get("path") or "")
        if not re.fullmatch(re.escape(prefix) + r"[a-f0-9]{32}\.(jpg|png|webp)", path):
            raise ValueError("Referensi foto jawaban tidak valid.")
        raw = bucket.download(path)
        if not raw or len(raw) > MAX_BYTES:
            raise ValueError("Foto jawaban tidak dapat dibaca dari penyimpanan.")
        yield f"paper-{position}.{path.rsplit('.', 1)[-1]}", raw
