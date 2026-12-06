"""Teacher's per-paper settings for the guided data-fit controls."""

FIELDS = {"linear": "graph_fit_linear", "quadratic": "graph_fit_quadratic"}
FORM_MARKER = "graph_fit_present"
LOCKED = "Siswa sudah mulai mengerjakan. Pengaturan fit grafik tidak dapat diubah."
SAVE_FAILED = "Pengaturan fit grafik belum tersimpan. Muat ulang, lalu coba lagi."


def effective(exam):
    """Only the calculator's existing authorization can enable either button."""
    allowed = exam.get("allow_calculator") is True
    return {model: allowed and exam.get(key) is True for model, key in FIELDS.items()}


def changed_fields(form, stored=None):
    """A caller/form without the control must not reset another teacher's choices."""
    if form.get(FORM_MARKER) != "1":
        return {}
    stored = stored or {}
    changes = {}
    for key in FIELDS.values():
        enabled = form.get(key) == "true"
        if enabled != (stored.get(key) is True):
            changes[key] = enabled
    return changes
