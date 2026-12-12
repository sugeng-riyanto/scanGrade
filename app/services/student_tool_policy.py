"""Per-exam opt-ins with compatible defaults for already configured exams."""

FIELDS = ("allow_graphing", "allow_stem_annotation", "allow_original_ink")
FORM_MARKER = "student_tools_settings_present"
LOCKED = "Ujian sudah terbit. Izin alat murid tidak dapat diubah."
SAVE_FAILED = "Izin alat murid belum tersimpan. Muat ulang lalu coba lagi."


def effective(exam):
    exam = exam or {}
    graph = exam.get("allow_graphing")
    return {
        "allow_graphing": exam.get("allow_calculator") is True if graph is None else graph is True,
        "allow_stem_annotation": exam.get("allow_stem_annotation") is not False,
        "allow_original_ink": exam.get("allow_original_ink") is True,
    }


def changed_fields(form, stored=None):
    """Absent markers from old forms cannot reset permissions."""
    if form.get(FORM_MARKER) != "1":
        return {}
    old = effective(stored)
    selected = {key: form.get(key) == "true" for key in FIELDS}
    if stored is None:
        return selected
    return {key: value for key, value in selected.items()
            if value != old[key] or (key == "allow_graphing" and stored.get(key) is None)}
