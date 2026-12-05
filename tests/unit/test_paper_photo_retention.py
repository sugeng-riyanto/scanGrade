from datetime import datetime, timedelta, timezone

import pytest

from app.services.paper_photo_retention import FinalReportPublication, dry_run, plan

PUBLISHED = datetime(2026, 12, 5, 16, 30, tzinfo=timezone(timedelta(hours=7)))
IDS = dict(school_id="school", exam_id="exam", submission_id="submission",
           student_id="student", report_revision="result-v1", photo_revision="photos-v1")


def policy(at, **overrides):
    values = dict(**IDS, publication=FinalReportPublication(**IDS, published_at=PUBLISHED),
                  school_opt_in=True, durable_report_verified=True, review_on_hold=False,
                  now=PUBLISHED + at)
    return plan(**(values | overrides))


@pytest.mark.parametrize(("elapsed", "notice", "zip_open", "due"), [
    (timedelta(days=18, microseconds=-1), False, True, False),
    (timedelta(days=18), True, True, False),
    (timedelta(days=21, microseconds=-1), True, True, False),
    (timedelta(days=21), False, False, True),
    (timedelta(days=22), False, False, True),
])
def test_exact_boundaries(elapsed, notice, zip_open, due):
    result = policy(elapsed)
    assert (result.show_reminder, result.zip_available, result.deletion_due) == (notice, zip_open, due)
    assert result.expires_at.astimezone(PUBLISHED.tzinfo).hour == 16
    assert result.expires_at - result.reminder_at == timedelta(days=3)


@pytest.mark.parametrize("override", [
    {"publication": None}, {"publication": FinalReportPublication(**IDS, published_at=None)}, {"school_opt_in": False}, {"durable_report_verified": False},
    {"review_on_hold": True}, {"review_on_hold": None}, {"school_id": "other"},
    {"exam_id": "other"}, {"student_id": "other"}, {"submission_id": "other"},
    {"report_revision": "result-v2"}, {"photo_revision": "photos-v2"},
    {"now": PUBLISHED.replace(tzinfo=None)}, {"now": PUBLISHED - timedelta(seconds=1)},
])
def test_unsafe_or_stale_cases_do_not_authorize_lifecycle(override):
    assert policy(timedelta(days=22), **override) is None


def test_dry_run_lists_only_exact_originals_after_cutoff():
    original = f"paper-answers/exam/submission/-1/{'0' * 32}.png"
    data = dict(exam_id="exam", submission_id="submission", indexes=[0],
                groups={"-1": [{"path": original}]})
    assert dry_run(lifecycle=policy(timedelta(days=20)), **data) == ()
    assert dry_run(lifecycle=policy(timedelta(days=21)), **data) == (original,)
    assert dry_run(lifecycle=None, **data) == ()
    foreign = original.replace("/submission/", "/other/")
    for groups in ({"-1": [{"path": original}, {"path": foreign}]},
                   {"-1": "broken"}, {"9": [{"path": original}]}):
        with pytest.raises(ValueError):
            dry_run(lifecycle=policy(timedelta(days=21)), **(data | {"groups": groups}))

    with pytest.raises(ValueError, match="another submission"):
        dry_run(lifecycle=policy(timedelta(days=21)),
                **(data | {"submission_id": "other", "groups": {"-1": [{"path": foreign}]}}))
