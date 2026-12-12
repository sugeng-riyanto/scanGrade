"""Actual subject participation, independent of tracks and teacher assignments."""

TABLE = "subject_pupil_exclusions"


def _scoped(db, school_id, year_id, subject_id):
    return (db.table(TABLE).select("class_id,student_id").eq("school_id", school_id)
            .eq("school_year_id", year_id).eq("subject_id", subject_id))


def excluded_pairs(db, school_id, year_id, subject_id, class_ids):
    if not (school_id and year_id and subject_id and class_ids):
        return set()
    rows = _scoped(db, school_id, year_id, subject_id).in_("class_id", class_ids).execute().data or []
    return {(str(r["class_id"]), str(r["student_id"])) for r in rows}


def set_participation(db, school_id, year_id, subject_id, class_id, student_id, included, actor_id):
    scope = {"school_id": school_id, "school_year_id": year_id, "subject_id": subject_id,
             "class_id": class_id, "student_id": student_id}
    if included:
        query = db.table(TABLE).delete()
        for field, value in scope.items():
            query = query.eq(field, value)
    else:
        query = db.table(TABLE).upsert({**scope, "set_by": actor_id}, on_conflict=",".join(scope))
    query.execute()
    actual = (str(class_id), str(student_id)) not in excluded_pairs(
        db, school_id, year_id, subject_id, [class_id])
    return actual
