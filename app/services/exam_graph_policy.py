"""Teacher's per-paper settings for the guided data-fit controls."""

BASE_MODELS = ("linear", "quadratic")
EXTENDED_MODELS = ("cubic", "exponential", "logarithmic", "power", "inverse")
FIELDS = {model: f"graph_fit_{model}" for model in BASE_MODELS + EXTENDED_MODELS}
FORM_MARKER = "graph_fit_present"
EXTENDED_FORM_MARKER = "graph_fit_extended_present"
LOCKED = "Siswa sudah mulai mengerjakan. Pengaturan fit grafik tidak dapat diubah."
SAVE_FAILED = "Pengaturan fit grafik belum tersimpan. Muat ulang, lalu coba lagi."


def effective(exam):
    """Guided fits require graph permission, not the scientific calculator."""
    from app.services.student_tool_policy import effective as tool_policy
    allowed = tool_policy(exam)["allow_graphing"]
    return {model: allowed and exam.get(key) is True for model, key in FIELDS.items()}


def changed_fields(form, stored=None):
    """A caller/form without the control must not reset another teacher's choices."""
    if form.get(FORM_MARKER) != "1":
        return {}
    stored = stored or {}
    changes = {}
    # A builder tab loaded before the extended controls existed must not
    # clear choices a teacher saved from a newer page.
    models = BASE_MODELS + (EXTENDED_MODELS if form.get(EXTENDED_FORM_MARKER) == "1" else ())
    for model in models:
        key = FIELDS[model]
        enabled = form.get(key) == "true"
        if enabled != (stored.get(key) is True):
            changes[key] = enabled
    return changes
