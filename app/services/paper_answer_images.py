"""Private answer-photo storage and best-effort OCR for teacher grading."""

from hashlib import sha256
from io import BytesIO
import json
import re
from uuid import uuid4

from PIL import Image, ImageOps, UnidentifiedImageError

from app.services import exam_media

PAPER_PACKET = -1  # Whole-pupil packet; not an exam question index.
MAX_IMAGES = 6
MAX_BYTES = 4 * 1024 * 1024
MAX_PIXELS = 20_000_000
FORMATS = {"JPEG": ("jpg", "image/jpeg"), "PNG": ("png", "image/png"),
           "WEBP": ("webp", "image/webp")}


OCR_LANGUAGES = frozenset(("subject", "eng", "ind", "ara", "chi_sim"))
MAX_TRANSCRIPT = 12000


def _language(choice, subject):
    if choice not in OCR_LANGUAGES:
        raise ValueError("Bahasa OCR tidak didukung / Unsupported OCR language.")
    if choice != "subject":
        return choice
    name = (subject or "").casefold()
    for labels, language in (
        (("mandarin", "chinese", "中文"), "chi_sim"),
        (("arab", "عربي"), "ara"),
        (("indonesia",), "ind"),
    ):
        if any(label in name for label in labels):
            return language
    return "eng"


def _available_languages():
    import pytesseract

    try:
        return set(pytesseract.get_languages())
    except (RuntimeError, OSError):
        return set()


def _ocr(image, available, language):
    import pytesseract

    if language not in available:
        return "", "language_unavailable"
    image = ImageOps.exif_transpose(image).convert("L")
    image.thumbnail((1700, 1700))
    try:
        # Sparse baseline lines in short right-to-left or CJK answers often
        # look like separate blocks to the default page segmentation.
        options = {"config": "--psm 6"} if language in ("ara", "chi_sim") else {}
        text = pytesseract.image_to_string(image, lang=language, timeout=3, **options).strip()[:MAX_TRANSCRIPT]
        return text, "draft" if text else "no_text"
    except (RuntimeError, OSError):
        return "", "failed"


def effective_transcript(image):
    return image.get("reviewed_transcript", image.get("transcript")) or ""


def revision(image):
    # A stale browser form may not replace another teacher's correction.
    serialized = json.dumps({k: v for k, v in image.items() if k != "teacher_ink"},
                            ensure_ascii=False, sort_keys=True)
    return sha256(serialized.encode("utf-8")).hexdigest()


def apply_teacher_ink(photos, patches):
    """Only bounded vector ink for existing immutable scoped photo references."""
    if len(patches) > MAX_IMAGES or any(len(raw) > 110_000 for raw in patches):
        raise ValueError("Anotasi foto terlalu besar.")
    changes = {}
    owned = {photo.get("path") for photo in photos}
    for raw in patches:
        patch = json.loads(raw)
        if not isinstance(patch, dict) or not isinstance(patch.get("path"), str):
            raise ValueError("Anotasi foto tidak valid.")
        path, strokes = patch["path"], patch.get("strokes")
        if (path not in owned or path in changes or not isinstance(strokes, list)
                or len(strokes) > 60):
            raise ValueError("Foto atau jumlah coretan tidak valid.")
        for stroke in strokes:
            if not isinstance(stroke, list) or not 1 <= len(stroke) <= 96:
                raise ValueError("Coretan foto tidak valid.")
            for point in stroke:
                if (not isinstance(point, list) or len(point) != 2
                        or any(type(n) is not int or not 0 <= n <= 1000 for n in point)):
                    raise ValueError("Koordinat anotasi tidak valid.")
        changes[path] = strokes
    return [dict(photo, teacher_ink=changes[photo["path"]])
            if photo.get("path") in changes else photo for photo in photos]


def transcript_markdown(photos):
    pages = []
    for position, photo in enumerate(photos, start=1):
        heading = f"## Page {position}"
        reviewed = "reviewed_transcript" in photo
        text = effective_transcript(photo)
        if not text:
            pages.append(f"{heading}\n\n" + ("[Reviewed: intentionally blank]" if reviewed else "[Needs review]"))
            continue
        status = "Teacher-reviewed transcript" if reviewed else "Unverified OCR draft"
        fence = "`" * max(3, 1 + max((len(run) for run in re.findall(r"`+", text)), default=0))
        pages.append(f"{heading}\n\n{status}\n\n{fence}\n{text}\n{fence}")
    return "\n\n".join(pages)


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


def store(supabase, exam, submission_id, index, files, choice="subject"):
    if not 1 <= len(files) <= MAX_IMAGES:
        raise ValueError("Pilih 1–6 foto.")
    language = _language(choice, exam.get("subject"))
    languages = _available_languages()
    prepared = []
    for file in files:
        raw, extension, content_type, image = _read(file)
        prepared.append((raw, extension, content_type, _ocr(image, languages, language)))
    prefix = _prefix(exam["id"], submission_id, index)
    saved = []
    try:
        exam_media.ensure_bucket(supabase)
        bucket = supabase.storage.from_(exam_media.MEDIA_BUCKET)
        for raw, extension, content_type, (transcript, status) in prepared:
            path = prefix + uuid4().hex + "." + extension
            bucket.upload(path, raw, {"content-type": content_type})
            saved.append({"path": path, "transcript": transcript, "ocr_language": language,
                          "ocr_status": status})
    except Exception as exc:
        import logging
        discard(supabase, saved)
        logging.getLogger(__name__).warning("Could not save photo to private paper storage", exc_info=True)
        raise ValueError("Penyimpanan foto sedang tidak tersedia. Foto belum tersimpan; coba lagi.") from exc
    return saved


def valid_path(exam_id, submission_id, index, path):
    prefix = _prefix(exam_id, submission_id, index)
    return isinstance(path, str) and re.fullmatch(
        re.escape(prefix) + r"[a-f0-9]{32}\.(jpg|png|webp)", path
    ) is not None


def _download(supabase, exam_id, submission_id, index, path):
    if not valid_path(exam_id, submission_id, index, path):
        raise ValueError("Referensi foto jawaban tidak valid.")
    raw = supabase.storage.from_(exam_media.MEDIA_BUCKET).download(path)
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError("Foto jawaban tidak dapat dibaca dari penyimpanan.")
    return raw


def original(supabase, exam_id, submission_id, index, image):
    path = str(image.get("path") or "")
    raw = _download(supabase, exam_id, submission_id, index, path)
    extension = path.rsplit(".", 1)[-1]
    return raw, next(mime for ext, mime in FORMATS.values() if ext == extension)


def retry(supabase, exam, submission_id, index, image, choice):
    language = _language(choice, exam.get("subject"))
    languages = _available_languages()
    # The teacher's reviewed transcription remains authoritative even after a retry.
    if language not in languages:
        return dict(image, ocr_language=language, ocr_status="language_unavailable", transcript="")
    raw = _download(supabase, exam["id"], submission_id, index, image["path"])
    _, _, _, decoded = _read(BytesIO(raw))
    transcript, status = _ocr(decoded, languages, language)
    return dict(image, transcript=transcript, ocr_language=language, ocr_status=status)


def discard(supabase, images):
    from flask import current_app

    if images:
        try:
            supabase.storage.from_(exam_media.MEDIA_BUCKET).remove([image["path"] for image in images])
        except Exception:
            current_app.logger.exception("Could not clean up detached paper images")


def attachments(supabase, exam_id, submission_id, index, images):
    for position, item in enumerate(images, start=1):
        path = str(item.get("path") or "")
        raw = _download(supabase, exam_id, submission_id, index, path)
        yield f"paper-{position}.{path.rsplit('.', 1)[-1]}", raw


def backup_zip(supabase, exam, submission, indexes):
    """Create a private, local-use backup for one verified submission."""
    import json
    from hashlib import sha256
    from tempfile import SpooledTemporaryFile
    from zipfile import ZIP_DEFLATED, ZipFile

    from app.services.essay_exchange import mapping

    feedback = mapping(submission.get("teacher_feedback"))
    groups = [(i, records(feedback, i)) for i in (PAPER_PACKET, *indexes)]
    groups = [(i, photos) for i, photos in groups if photos]
    if not groups:
        raise FileNotFoundError("Tidak ada foto jawaban.")
    if any(len(photos) > MAX_IMAGES for _, photos in groups):
        raise ValueError("Jumlah foto di luar batas.")
    spool = SpooledTemporaryFile(max_size=2 * 1024 * 1024, mode="w+b")
    try:
        with ZipFile(spool, "w", ZIP_DEFLATED) as archive:
            items, total = [], 0
            for i, photos in groups:
                folder = "Semua-lembar" if i == PAPER_PACKET else f"Soal-{i + 1:03d}"
                for pos, (name, raw) in enumerate(attachments(
                    supabase, exam["id"], submission["id"], i, photos
                )):
                    total += len(raw)
                    if total > 128 * 1024 * 1024:
                        raise ValueError("Cadangan terlalu besar.")
                    path = f"{folder}/{name}"
                    archive.writestr(path, raw)
                    items.append({"file": path, "sha256": sha256(raw).hexdigest(),
                                  "teacher_ink": photos[pos].get("teacher_ink", [])})
                archive.writestr(f"{folder}/Transkripsi.md", transcript_markdown(photos))
            data = {"format_version": 1, "exam_id": exam["id"],
                    "submission_id": submission["id"], "student_id": submission["student_id"],
                    "published": bool(submission.get("is_published")), "photos": items,
                    "scores": mapping(feedback.get("scores")),
                    "comments": mapping(feedback.get("comments")),
                    "grading_decisions": mapping(feedback.get("grading_decisions"))}
            archive.writestr("Hasil-Koreksi.json", json.dumps(data, ensure_ascii=False, indent=2))
            archive.writestr("BACA-INI.txt",
                             "Cadangan privat untuk guru / Private teacher backup.\n"
                             "Simpan hanya di perangkat yang disetujui sekolah.\n"
                             "Jangan unggah ZIP ini ke layanan AI atau bagikan ke murid lain.\n"
                             "Draf OCR bukan koreksi final.\n")
        spool.seek(0)
        return spool
    except BaseException:
        spool.close()
        raise
