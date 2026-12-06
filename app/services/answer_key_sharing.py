"""Access to the explicitly shared teacher copy of an exam."""
from secrets import token_urlsafe

from flask import make_response, render_template

from app.services import answer_key_report as report
from app.services import answer_key_visuals as visuals
from app.services.pdf_service import local_path_for_url
from app.utils.helpers import row_or_none

_TABLE = "answer_key_shares"


def token_for_exam(db, exam_id):
    # A teacher often opens this private editor before publishing a share.
    # Read a bounded list: gateways that send 204 for no singular row must
    # not make the unshared exam's answer-key editor return HTTP 500.
    rows = db.table(_TABLE).select("token").eq("exam_id", exam_id).limit(1).execute().data or []
    return rows[0]["token"] if rows else None


def publish(db, exam_id):
    db.table(_TABLE).upsert(
        {"exam_id": exam_id, "token": token_urlsafe(32)},
        on_conflict="exam_id", ignore_duplicates=True,
    ).execute()


def revoke(db, exam_id):
    db.table(_TABLE).delete().eq("exam_id", exam_id).execute()


def shared_exam(db, token):
    fields = ("title,question_types,answer_key,question_rubrics,question_texts,"
              "question_pages,question_stimuli,pdf_url,total_questions")
    row = row_or_none(db.table(_TABLE).select(f"exams!inner({fields})")
                      .eq("token", token).maybe_single().execute())
    return row["exams"] if row else None


def preview(exam):
    def render(title, rows, source):
        def content(text):
            return [(label, report.image_url(png) if png else None)
                    for label, png in visuals.blocks(text)]

        questions = []
        remaining_clips = 24
        for row in rows:
            pictures = []
            for page, clip in row.clips[:remaining_clips]:
                pictures.append(report.image_url(report._page_image(source[page], clip).getvalue()))
            remaining_clips -= len(pictures)
            questions.append({
                "number": row.number,
                "kind": row.kind,
                "blocks": [content(block) for block in report._question_blocks(row)],
                "pictures": pictures,
                "answer": content(row.answer),
            })
        appendix = []
        appendix_truncated = False
        if source and not all(row.clips for row in rows):
            appendix = [report.image_url(report._page_image(source[i]).getvalue())
                        for i in range(min(source.page_count, 24))]
            appendix_truncated = source.page_count > len(appendix)
        return render_template("answer_key_shared.html", title=title, questions=questions,
                               appendix=appendix, appendix_truncated=appendix_truncated)

    path = local_path_for_url(exam.get("pdf_url"))
    response = make_response(report.render_report(exam, render, path))
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; style-src 'self'; font-src 'self'; "
        "img-src data:; script-src 'self'; base-uri 'none'; frame-ancestors 'none'"
    )
    response.cache_control.no_store = True
    return response
