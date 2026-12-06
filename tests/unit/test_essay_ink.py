"""Raw equation ink keeps its raster and plain-text placement separate."""
from base64 import b64encode
from io import BytesIO

from PIL import Image, PngImagePlugin

from app.services.essay_ink import (
    essay_ink_parts, essay_ink_plain_text, sanitize_essay_ink_answers,
)

ID = "a" * 32
MARKER = f"[[SGINK_{ID}]]"


def _sample(size=(20, 10), fmt="PNG", **kwargs):
    image = Image.new("RGB", size, "white")
    img = BytesIO()
    image.save(img, format=fmt, **kwargs)
    return "data:image/png;base64," + b64encode(img.getvalue()).decode("ascii")


def test_verified_raster_survives_roundtrip_inline_and_between_existing_newlines():
    src = _sample()
    for before, after in [
        ("Sebelum ", " sesudah"), ("Baris awal\n\n", "\nBaris akhir"),
        ("简体中文：", "，继续作答。"), ("\nمرحبا\n", "\nكيف حالك؟"),
        ("日本語 한국어 ", " τέλος"),
    ]:
        text = f"{before}{MARKER}{after}"
        answers = {"0": {"text": text, "paragraphs": [{"html": f"<p>{text}</p>"}],
                         "ink_inserts": {ID: src}, "pages": {"0": {"canvas": "unchanged"}}}}
        assert sanitize_essay_ink_answers(answers, '{"0":"essay_text"}') == answers
        stored = answers["0"]
        assert stored["text"] == text
        assert stored["pages"]["0"]["canvas"] == "unchanged"
        assert essay_ink_parts(stored, text) == [{"text": before}, {"src": src}, {"text": after}]
        assert essay_ink_plain_text(stored, text) == before + "[Tulisan tangan]" + after


def test_non_essay_orphan_svg_truncation_dimension_and_png_metadata_do_not_render():
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("Comment", "not accepted")
    expected = _sample()
    payloads = [
        ("mcq", MARKER, expected), ("essay", "orphan", expected),
        ("essay", MARKER, "<img src=x onerror=alert(1)>"),
        ("essay", MARKER, "data:image/svg+xml;base64,PHN2Zy8+"),
        ("essay", MARKER, expected[:-12]), ("essay", MARKER, _sample((865, 13))),
        ("essay", MARKER, _sample(fmt="JPEG")), ("essay", MARKER, _sample(pnginfo=metadata)),
    ]
    for question_type, text, source in payloads:
        answer = {"text": text, "ink_inserts": {ID: source}, "paragraphs": ["never touched"]}
        assert essay_ink_parts(answer, text) == [{"text": text}] or question_type == "mcq"
        result = sanitize_essay_ink_answers({"0": answer}, {"0": question_type})["0"]
        assert result == {"text": text, "paragraphs": ["never touched"]}


def test_attempt_and_per_essay_limits_and_duplicate_presentation():
    src = _sample()
    records = {f"{i:032x}": src for i in range(7)}
    marker = lambda identifier: f"[[SGINK_{identifier}]]"
    text = " ".join(map(marker, records))
    answers = {str(n): {"text": text, "ink_inserts": dict(records)} for n in range(3)}
    sanitize_essay_ink_answers(answers, {q: "essay" for q in answers})
    assert [len(a.get("ink_inserts", {})) for a in answers.values()] == [6, 6, 0]
    token = marker(next(iter(records)))
    fragment = essay_ink_parts({"ink_inserts": records}, token * 3)
    assert fragment == [{"src": src}, {"text": token * 2}]


def test_route_draft_roundtrip_and_removal_preserve_text(app, monkeypatch):
    from tests.unit.test_sync_authority import NOW, sitting, sync
    from app.services.essay_text import essay_answer_text
    from app.services.essay_ink import essay_ink_parts
    from io import BytesIO
    from base64 import b64encode
    from PIL import Image

    canvas = BytesIO()
    Image.new("RGB", (12, 8), "white").save(canvas, "PNG")
    key = "1234567890abcdef" * 2
    image = "data:image/png;base64," + b64encode(canvas.getvalue()).decode()
    marker = f"[[SGINK_{key}]]"
    text = f"简体中文：开始\n\n{marker}\n\nمَرْحَبًا"
    answer = {"type": "essay", "text": text, "paragraphs": [{"text": text}],
              "ink_inserts": {key: image}, "pages": {}}
    sb, row = sitting(started=NOW - 120, exam_over={"question_types": {"0": "essay"}, "allow_original_ink": True})
    row = sb.table("submissions").rows[0]
    payload = {"answers": {"0": answer}}
    body, status = sync(sb, monkeypatch, app, payload=payload)
    assert status == 200 and body["saved"]
    read = row["answers"]["0"]
    assert read["ink_inserts"] == {key: image}
    assert essay_answer_text(read) == "简体中文：开始\n\n[Tulisan tangan]\n\nمَرْحَبًا"
    assert essay_ink_parts(read, essay_answer_text(read, keep_ink_markers=True)) == [
        {"text": "简体中文：开始\n\n"}, {"src": image}, {"text": "\n\nمَرْحَبًا"}
    ]
    body, status = sync(sb, monkeypatch, app, clock=[NOW + 15], payload={
        "rev": body["rev"], "answers": {"0": {
            "type": "essay", "text": "Teks baru", "paragraphs": [], "pages": {},
            "ink_inserts": {key: image},
        }},
    })
    assert status == 200 and body["saved"]
    assert "ink_inserts" not in row["answers"]["0"]
    assert essay_answer_text(row["answers"]["0"]) == "Teks baru"


def test_editor_inserts_without_deleting_selected_text_or_existing_breaks():
    import shutil
    import subprocess
    from pathlib import Path

    import pytest

    if not shutil.which("node"):
        pytest.skip("Node is not installed")
    root = Path(__file__).resolve().parents[2]
    subprocess.run(["node", "-e", r"""
      const assert = require('node:assert/strict');
      const fs = require('fs');
      const {JSDOM} = require('jsdom');
      const {window} = new JSDOM('<div id="edit" contenteditable="true"></div>', {
        pretendToBeVisual:true, runScripts:'outside-only'
      });
      window.eval(fs.readFileSync('app/static/js/essay-ink.js','utf8'));
      const api=window.SGEssayInk, doc=window.document, edit=doc.getElementById('edit');
      const key='0'.repeat(32), marker='[[SGINK_'+key+']]';
      const data='data:image/png;base64,iVBORw0KGgoAAAANSUhEUg==';
      function prepare(html,index,start,end=start) {
        edit.innerHTML=html;
        const range=doc.createRange(), node=edit.childNodes[index];
        range.setStart(node,start); range.setEnd(node,end);
        window.getSelection().removeAllRanges();
        window.getSelection().addRange(range);
      }
      prepare('A<br><br>B',2,0);
      assert.equal(api.insert(edit,data,true,key,'Handwriting'),true);
      assert.equal(api.storageHtml(edit),'A<br>'+marker+'<br>B');
      api.restore(edit,api.storageHtml(edit),{[key]:data},'Handwriting');
      assert.equal(edit.querySelector('img').getAttribute('src'),data);
      assert.equal(api.storageHtml(edit),'A<br>'+marker+'<br>B');
      prepare('ABC DEF',0,0,3);
      assert.equal(api.insert(edit,data,false,key,'Handwriting'),true);
      assert.equal(api.storageHtml(edit),'ABC'+marker+' DEF');
      for (const [before,after,separate] of [
        ['简体中文：','，继续作答。',false],
        ['مَرْحَبًا ',' كيف حالك؟',false],
        ['한국어 日本語',' ελληνικά',true]
      ]) {
        prepare(before+after,0,before.length);
        assert.equal(api.insert(edit,data,separate,key,'Handwriting'),true);
        const br=separate?'<br>':'', stored=before+br+marker+br+after;
        assert.equal(api.storageHtml(edit),stored);
        api.restore(edit,stored,{[key]:data},'Handwriting');
        assert.equal(edit.querySelector('bdi.sg-answer-ink-marker[dir=ltr]').textContent,marker);
        assert.equal(api.storageHtml(edit),stored);
      }
      prepare('ABC DEF',0,3);
      api.insert(edit,'x²\nF=ma',true);
      assert.equal(edit.innerHTML,'ABC<br>x²<br>F=ma<br> DEF');
    """], cwd=root, check=True)


def test_text_only_ai_will_not_queue_scoring_a_handwriting_placeholder(app):
    from app.routes.api import _queue_one
    from app.services.ai_grading_suggestion import requires_visual_review
    answer = {"type": "essay", "text": "Teks dengan tulisan tangan",
              "ink_inserts": {"0" * 32: "stored visual evidence"}}
    exam = {"id": "e", "total_questions": 1, "question_types": {"0": "essay"},
            "question_weights": {"0": 10}, "_answers": {"0": answer}}
    assert not requires_visual_review({"text": "E=mc²"})
    assert requires_visual_review(answer)
    with app.test_request_context():
        assert _queue_one(submission={"id": "fixture"}, exam=exam, question_index=0,
                          answer_override="Partial text") == (None, "handwriting")


def test_teacher_detail_displays_canvas_essay_insert_between_lines(app):
    from tests.unit.test_ai_essay_grading import EXAM_VIEW, SUBMISSION_VIEW, _signed_in

    src = _sample()
    exam = dict(EXAM_VIEW, question_types={"0": "mcq", "1": "essay_canvas"})
    text = f"Awal <b>\n{MARKER}\nAkhir"
    submission = dict(SUBMISSION_VIEW, answers={"1": {
        "type": "essay_canvas", "text": text, "ink_inserts": {ID: src},
    }})
    with _signed_in(app, "/teacher/grade/sub-1"):
        rendered = app.jinja_env.get_template("teacher/grade_detail.html").render(
            submission=submission, exam=exam, exam_id="exam-1",
            student={"full_name": "Siswa Uji"}, ai_suggestions={},
        )
    expected = ('Awal &lt;b&gt;\n<img class="sg-answer-ink-image" '
                f'src="{src}" alt="Tulisan tangan siswa">\nAkhir')
    assert expected in rendered


def test_transparent_canvas_png_remains_transparent_in_storage():
    from PIL import ImageDraw

    image = Image.new("RGBA", (60, 35), (0, 0, 0, 0))
    ImageDraw.Draw(image).line((5, 5, 50, 29), fill=(20, 25, 36, 255), width=3)
    out = BytesIO()
    image.save(out, format="PNG")
    png = "data:image/png;base64," + b64encode(out.getvalue()).decode("ascii")
    answer = {"0": {"text": MARKER, "ink_inserts": {ID: png}}}
    sanitize_essay_ink_answers(answer, {"0": "essay_text"})
    assert essay_ink_parts(answer["0"], MARKER) == [{"src": png}]
