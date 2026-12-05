"""Editable graph metadata remains bounded and belongs to the existing answer."""
from base64 import b64encode
from copy import deepcopy
from io import BytesIO

from PIL import Image

from app.services.exam_graph_answers import MAX_PER_ATTEMPT, MAX_IMAGE_CHARS, sanitize_graph_answers
from tests.unit.test_sync_authority import NOW, sitting, sync


def picture(fmt="JPEG", size=(80, 50)):
    raw = BytesIO()
    Image.new("RGB", size, "#ffffff").save(raw, format=fmt)
    return f"data:image/{fmt.lower()};base64," + b64encode(raw.getvalue()).decode()


def layer(identifier="graph-1"):
    return {"id": identifier, "x": .1, "y": .2, "w": .5, "h": .4, "src": picture()}


def page(identifier="graph-1"):
    return {"graph_objects": [layer(identifier)], "graph_ink": picture("PNG"), "canvas": picture("PNG")}


def answer(layer_page):
    return {"type": "essay", "text": "Paragraph stays", "pages": {"0": layer_page}}


def test_graphs_reject_external_or_oversized_images_and_keep_flattened_evidence():
    for bad in ("https://example.invalid/img.jpg",
                "data:image/svg+xml;base64,PHN2Zz4=",
                "data:image/jpeg;base64,AAAA",
                picture(size=(900, 8))):
        stored_page = page()
        stored_page["graph_objects"][0]["src"] = bad
        answers = {"0": answer(stored_page)}
        sanitize_graph_answers(answers, {"0": "essay"})
        assert "graph_objects" not in stored_page and "graph_ink" not in stored_page
        assert stored_page["canvas"].startswith("data:image/png;")
        assert answers["0"]["text"] == "Paragraph stays"


def test_wrong_kind_oversize_ink_and_out_of_bounds_never_become_editable():
    wrong_question = page()
    bad_bounds = page()
    bad_bounds["graph_objects"][0]["x"] = .99
    bad_ink = page()
    bad_ink["graph_ink"] = picture("PNG", size=(3000, 3000))
    answers = {"0": answer(wrong_question), "1": {"pages": {"0": bad_bounds, "1": bad_ink}}}
    sanitize_graph_answers(answers, {"0": "choice", "1": "essay_text"})
    assert all("graph_objects" not in x and x.get("canvas") for x in (wrong_question, bad_bounds, bad_ink))


def test_light_autosave_recovery_preserves_other_pupil_and_explicit_delete(app, monkeypatch):
    original = page()
    supa, _ = sitting(started=NOW - 300, updated=NOW - 30,
                      answers={"0": answer(deepcopy(original))}, rev=4,
                      exam_over={"question_types": {"0": "essay"}})
    db = supa.table("submissions")
    peer = dict(db.rows[0], id="sub-peer", student_id="peer", answers={"0": answer(page("peer"))})
    db.rows.append(deepcopy(peer))

    # Ordinary text sync does not resend graph pixels, but the server keeps them.
    result, status = sync(supa, monkeypatch, app, payload={
        "answers": {"0": {"type": "essay", "text": "Text update", "pages": {} }}, "rev": 4
    })
    assert status == 200 and result["saved"]
    assert db.rows[0]["answers"]["0"]["pages"]["0"] == original
    assert db.rows[1] == peer

    # An explicit empty list is a deletion, not an omitted lightweight field.
    result, status = sync(supa, monkeypatch, app, clock=[NOW + 20], payload={
        "answers": {"0": answer({"graph_objects": [], "graph_ink": None, "canvas": None})},
        "rev": result["rev"],
    })
    assert status == 200 and result["saved"]
    assert db.rows[0]["answers"]["0"]["pages"]["0"] == {
        "graph_objects": [], "graph_ink": None, "canvas": None,
    }
    assert db.rows[1] == peer


def test_graph_budget_applies_across_the_whole_answer_and_keeps_ink():
    pages = {}
    for number in range(MAX_PER_ATTEMPT + 1):
        pages[str(number)] = page(f"graph-{number}")
    # A graph with a safe-looking media type but too many bytes is not editable.
    oversized = page("oversized")
    oversized["graph_objects"][0]["src"] = "data:image/jpeg;base64," + "A" * MAX_IMAGE_CHARS
    answers = {"0": {"pages": pages}, "1": answer(oversized)}
    sanitize_graph_answers(answers, {"0": "essay", "1": "essay"})
    assert sum(len(pg.get("graph_objects", [])) for pg in pages.values()) == MAX_PER_ATTEMPT
    assert all(pg.get("canvas") for pg in pages.values())
    assert "graph_objects" not in oversized and oversized["canvas"]
