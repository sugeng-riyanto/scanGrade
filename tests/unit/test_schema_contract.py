"""The code, the SQL this repository carries, and the API must agree.

Every failure this guards against is quiet. A `select` naming a column that does not
exist is refused by PostgREST with 42703 and a `try/except` renders an empty page — an
empty audit log, a roster with nobody on it, a privacy export without the violations.
And a policy written without a `TO` clause applies to `PUBLIC`, so with the anon key
that ships in every page an anonymous caller could read `exams.answer_key` for every
published paper. Both were live in this database when the check was written.

The tests below pin three separate things: that the readers read SQL correctly (a
checker that invents columns teaches its reader to ignore it), that the verdict is the
*state* after the files are applied rather than the *history* of what they once said
(028 closes holes 002 and 007 opened, and a check that cannot see a DROP reports them
for ever), that the repository as it stands passes, and that no two migration files
claim the same number — which is the one defect whose only symptom is a *sentence*:
`migration 064` stops naming a file, and the ledger and the directory disagree about
which migration was applied without either of them raising anything.
"""
from __future__ import annotations

import ast
import os
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from deploy import schema_contract as sc  # noqa: E402


# ── the SQL readers ─────────────────────────────────────────────────────────

class TestReadingWhatTheSqlCreates:
    def test_a_create_table_gives_its_columns(self, tmp_path):
        (tmp_path / "001.sql").write_text(
            "CREATE TABLE IF NOT EXISTS profiles (\n"
            "    id UUID PRIMARY KEY,\n"
            "    full_name TEXT,\n"
            "    role TEXT NOT NULL\n"
            ");\n", encoding="utf-8")
        assert sc.schema_from_migrations(tmp_path)["profiles"] == {"id", "full_name", "role"}

    def test_a_table_level_constraint_is_not_a_column(self, tmp_path):
        (tmp_path / "001.sql").write_text(
            "CREATE TABLE t (\n  id UUID,\n  a TEXT,\n"
            "  PRIMARY KEY (id),\n  UNIQUE (a),\n  CONSTRAINT x CHECK (a <> '')\n);\n",
            encoding="utf-8")
        assert sc.schema_from_migrations(tmp_path)["t"] == {"id", "a"}

    def test_a_comma_inside_a_json_default_does_not_split_a_column(self, tmp_path):
        """The defect the live run found: four \"columns\" invented from one default."""
        (tmp_path / "001.sql").write_text(
            "CREATE TABLE teacher_ai_settings (\n"
            "  id UUID,\n"
            "  prompts JSONB DEFAULT '{\"feedback\": {\"range\": true, \"tone\": false}}',\n"
            "  school_id UUID\n"
            ");\n", encoding="utf-8")
        cols = sc.schema_from_migrations(tmp_path)["teacher_ai_settings"]
        assert cols == {"id", "prompts", "school_id"}, cols

    def test_a_hyphenated_table_name_is_read(self, tmp_path):
        (tmp_path / "001.sql").write_text(
            'CREATE TABLE IF NOT EXISTS "school-payment-demo" (\n  id BIGINT,\n  created_at TIMESTAMPTZ\n);\n',
            encoding="utf-8")
        assert "school-payment-demo" in sc.schema_from_migrations(tmp_path)

    def test_alter_adds_every_column_it_names(self, tmp_path):
        (tmp_path / "001.sql").write_text(
            "CREATE TABLE p (id UUID);\n"
            "ALTER TABLE p ADD COLUMN a TEXT, ADD COLUMN IF NOT EXISTS b INT;\n",
            encoding="utf-8")
        assert {"id", "a", "b"} <= sc.schema_from_migrations(tmp_path)["p"]

    def test_a_temporary_rename_column_does_not_survive_the_migration(self, tmp_path):
        """Migration 024 moves `pengumuman.school_id` through `school_id_new`."""
        (tmp_path / "024.sql").write_text(
            "ALTER TABLE pengumuman ADD COLUMN IF NOT EXISTS school_id_new UUID;\n"
            "UPDATE pengumuman SET school_id_new = NULL;\n"
            "ALTER TABLE pengumuman DROP COLUMN IF EXISTS school_id_new;\n",
            encoding="utf-8")
        assert "school_id_new" not in sc.schema_from_migrations(tmp_path)["pengumuman"]

    def test_an_alter_add_is_read_as_a_column(self, tmp_path):
        (tmp_path / "001.sql").write_text(
            "CREATE TABLE exams (id UUID);\nALTER TABLE exams ADD COLUMN tmp_page_new INT;\n",
            encoding="utf-8")
        assert "tmp_page_new" in sc.schema_from_migrations(tmp_path)["exams"]

    def test_a_view_with_a_column_list_is_read_like_a_table(self, tmp_path):
        (tmp_path / "001.sql").write_text(
            "CREATE OR REPLACE VIEW active_school_years\n"
            "    (id, school_id, name, is_active)\n"
            "AS SELECT id, school_id, name, is_active FROM school_years WHERE is_active;\n",
            encoding="utf-8")
        assert sc.schema_from_migrations(tmp_path)["active_school_years"] == {
            "id", "school_id", "name", "is_active"}

    def test_every_source_file_is_opened(self):
        """The 72-name lesson: the base tables are not in `migrations/`."""
        names = {p.name for p in sc.sql_files()}
        assert "schema.sql" in names, "the base tables live here"
        assert "_COMPLETE_SETUP.sql" in names, "the AI and billing tables live here"
        assert "profiles_policies.sql" in names or any(
            p.parent.name == "policies" for p in sc.sql_files())
        assert any(n.startswith("027") for n in names)


# ── the code reader ─────────────────────────────────────────────────────────

class TestReadingWhatTheCodeNames:
    def _refs(self, tmp_path, source):
        (tmp_path / "app").mkdir()
        (tmp_path / "app" / "route.py").write_text(source, encoding="utf-8")
        return sc.references(tmp_path)

    def test_a_select_records_each_column(self, tmp_path):
        refs = self._refs(tmp_path,
                          'def f():\n    return sb.table("exams").select("id, title, answer_key").execute()\n')
        assert {(r["name"], r["owner"]) for r in refs if r["kind"] == "column"} == {
            ("id", "exams"), ("title", "exams"), ("answer_key", "exams")}

    def test_an_embed_records_the_table_and_its_columns(self, tmp_path):
        refs = self._refs(tmp_path,
                          'def f():\n'
                          '    return sb.table("audit_logs").select("*, profiles!inner(full_name, phone)").execute()\n')
        assert ("profiles", None) in {(r["name"], r["owner"]) for r in refs}
        assert ("full_name", "profiles") in {(r["name"], r["owner"]) for r in refs}

    def test_a_select_finding_names_the_file_and_line(self, tmp_path):
        """A report that says \"select of profiles\" sends the reader through the tree."""
        refs = self._refs(tmp_path, 'X = 1\n\n\ndef f():\n    return sb.table("p").select("email").execute()\n')
        site = [r["where"] for r in refs if r["name"] == "email"][0]
        assert "app/route.py:5" in site, site

    def test_a_select_written_as_a_constant_is_read(self, tmp_path):
        """The reader used to understand only a literal, and that is how a column no
        migration has ever created lived inside `app/routes/seb.py`'s `EXAM_COLUMNS`:
        every SEB route answered PostgREST 42703 against the live database and this
        tool reported the release clean, because it never read the line."""
        refs = self._refs(
            tmp_path,
            'COLS = "id, seb_config_key"\n\n\ndef f():\n'
            '    return sb.table("exams").select(COLS).execute()\n')
        assert {r["name"] for r in refs if r["kind"] == "column"} == {
            "id", "seb_config_key"}

    def test_a_select_assembled_from_constants_is_read(self, tmp_path):
        """`deadline_service` writes `"exams(" + EXAM_COLUMNS + ")"`: an embed of a
        real table, so the columns inside it are the embed's, not the caller's."""
        refs = self._refs(
            tmp_path,
            'COLS = "id, title"\n\n\ndef f():\n'
            '    return sb.table("submissions").select("id, exams(" + COLS + ")").execute()\n')
        assert ("title", "exams") in {(r["name"], r["owner"]) for r in refs}
        assert ("id", "submissions") in {(r["name"], r["owner"]) for r in refs}

    def test_a_name_in_a_filter_is_not_read_as_a_column(self, tmp_path):
        """Only `select` resolves names. A filter holds a *value*, so reading
        `eq("exam_id", exam_key)` as a column named `exam_key` would be noise — and a
        guard that fails on code gets deleted."""
        refs = self._refs(
            tmp_path,
            'def f(exam_key):\n    return sb.table("exams").select("id").eq("exam_id", exam_key).execute()\n')
        assert {r["name"] for r in refs if r["kind"] == "column"} == {"id", "exam_id"}

    def test_filters_order_and_writes_are_recorded(self, tmp_path):
        refs = self._refs(tmp_path,
                          'def f():\n'
                          '    return (sb.table("submissions").select("id").eq("exam_id", "x")\n'
                          '            .order("created_at").insert({"score": 1}).execute())\n')
        assert {(r["name"], r["where"].split()[0]) for r in refs} >= {
            ("id", "select"), ("exam_id", "filter"), ("created_at", "order"), ("score", "write")}

    def test_a_column_on_a_table_no_file_declares_is_not_a_finding(self, tmp_path):
        """Otherwise every embed into an undeclared table would be noise."""
        schema = {"exams": {"id"}}
        refs = [{"kind": "column", "name": "whatever", "owner": "mystery_table", "where": "x"}]
        assert sc.findings(schema, refs) == []

    def test_a_column_the_table_lacks_is_a_finding(self, tmp_path):
        schema = {"profiles": {"id", "full_name"}}
        refs = [{"kind": "column", "name": "email", "owner": "profiles", "where": "app/x.py:9"}]
        found = sc.findings(schema, refs)
        assert len(found) == 1 and found[0]["name"] == "email"


# ── who a policy lets in ────────────────────────────────────────────────────

def _policies(tmp_path, *files):
    for name, body in files:
        (tmp_path / name).write_text(body, encoding="utf-8")
    return sc.open_policies(tmp_path)


class TestPoliciesOpenToAnyone:
    def test_a_true_policy_with_no_to_clause_is_open(self, tmp_path):
        found = _policies(tmp_path, ("001.sql", 'CREATE POLICY "p" ON exams FOR SELECT USING (true);\n'))
        assert [f["name"] for f in found] == ["exams.p"]

    def test_the_measured_answer_key_policy_is_open(self, tmp_path):
        found = _policies(tmp_path, ("001.sql",
                                     'CREATE POLICY "exams_select_active" ON exams FOR SELECT\n'
                                     "    USING (status = 'active' AND is_published = TRUE);\n"))
        assert [f["name"] for f in found] == ["exams.exams_select_active"]

    def test_to_authenticated_closes_it(self, tmp_path):
        found = _policies(tmp_path, ("001.sql",
                                     'CREATE POLICY "p" ON exams FOR SELECT TO authenticated USING (true);\n'))
        assert found == []

    @pytest.mark.parametrize("predicate", [
        "auth.uid() = id", "public._is_role('guru')", "school_id = public._user_school_id()",
        "recipient_id = auth.uid()",
    ])
    def test_a_predicate_that_needs_a_session_closes_it(self, tmp_path, predicate):
        found = _policies(tmp_path, ("001.sql",
                                     f'CREATE POLICY "p" ON exams FOR SELECT USING ({predicate});\n'))
        assert found == [], f"{predicate} should count as needing a session"

    def test_a_later_drop_closes_it(self, tmp_path):
        """State, not history — otherwise 028 can never make this gate pass."""
        found = _policies(
            tmp_path,
            ("001.sql", 'CREATE POLICY "exams_select_active" ON exams FOR SELECT USING (true);\n'),
            ("028.sql", 'DROP POLICY IF EXISTS "exams_select_active" ON exams;\n'),
        )
        assert found == [], "the drop was ignored, so the gate reports a closed hole for ever"

    def test_drop_then_create_in_one_file_ends_with_the_policy_present(self, tmp_path):
        found = _policies(tmp_path, ("028.sql",
                                     'DROP POLICY IF EXISTS "p" ON exams;\n'
                                     'CREATE POLICY "p" ON exams FOR SELECT TO authenticated USING (true);\n'))
        assert found == []

    def test_drop_then_create_still_open_is_reported(self, tmp_path):
        found = _policies(tmp_path, ("028.sql",
                                     'DROP POLICY IF EXISTS "p" ON exams;\n'
                                     'CREATE POLICY "p" ON exams FOR SELECT USING (true);\n'))
        assert [f["name"] for f in found] == ["exams.p"]

    def test_a_recreated_policy_replaces_the_old_verdict(self, tmp_path):
        found = _policies(
            tmp_path,
            ("001.sql", 'CREATE POLICY "p" ON exams FOR SELECT USING (true);\n'),
            ("028.sql", 'DROP POLICY IF EXISTS "p" ON exams;\n'
                        'CREATE POLICY "p" ON exams FOR SELECT USING (false);\n'),
        )
        assert [f["name"] for f in found] == ["exams.p"], "the new body should be what is judged"


class TestViewsThatSkipRowLevelSecurity:
    def test_a_view_without_security_invoker_is_reported(self, tmp_path):
        found = _policies(tmp_path, ("001.sql", "CREATE VIEW v (a) AS SELECT a FROM t;\n"))
        assert [f["kind"] for f in found] == ["view"]

    def test_an_alter_view_in_a_later_file_closes_it(self, tmp_path):
        found = _policies(
            tmp_path,
            ("001.sql", "CREATE VIEW v (a) AS SELECT a FROM t;\n"),
            ("028.sql", "ALTER VIEW v SET (security_invoker = true);\n"),
        )
        assert found == []

    def test_a_view_that_is_never_altered_is_still_reported(self, tmp_path):
        found = _policies(
            tmp_path,
            ("001.sql", "CREATE VIEW v (a) AS SELECT a FROM t;\n"
                        "CREATE VIEW w (b) AS SELECT b FROM t;\n"),
            ("028.sql", "ALTER VIEW v SET (security_invoker = true);\n"),
        )
        assert [f["name"] for f in found] == ["w"]


# ── the role vocabulary is a database fact ──────────────────────────────────

class TestTheRoleVocabulary:
    def test_the_last_check_constraint_wins(self, tmp_path):
        """`schema.sql` says student/teacher/admin; 007 replaces it with the four in use.
        A union would excuse a legacy name by finding it in the constraint it replaced."""
        (tmp_path / "schema.sql").write_text(
            "role TEXT CHECK (role IN ('student', 'teacher', 'admin'))", encoding="utf-8")
        (tmp_path / "007_multi.sql").write_text(
            "ALTER TABLE profiles ADD CONSTRAINT profiles_role_check\n"
            "    CHECK (role IN ('super_admin', 'admin_sekolah', 'guru', 'murid'));\n",
            encoding="utf-8")
        assert sc.role_vocabulary(tmp_path) == {"super_admin", "admin_sekolah", "guru", "murid"}

    def test_a_comparison_against_a_legacy_name_is_found(self, tmp_path):
        src = tmp_path / "app"
        src.mkdir()
        (src / "x.py").write_text('if user_role == "admin":\n    pass\n', encoding="utf-8")
        found = sc.role_mismatches({"guru", "murid"}, src)
        assert [f["name"] for f in found] == ["admin"]

    def test_a_comparison_against_a_live_name_is_not(self, tmp_path):
        src = tmp_path / "app"
        src.mkdir()
        (src / "x.py").write_text(
            'if user_role == "guru":\n    pass\n'
            'if role in ("admin_sekolah", "super_admin"):\n    pass\n'
            'if role != "murid":\n    pass\n', encoding="utf-8")
        assert sc.role_mismatches({"guru", "murid", "admin_sekolah", "super_admin"}, src) == []

    def test_this_repository_only_compares_against_roles_the_database_has(self):
        vocab = sc.role_vocabulary()
        # Six roles now: the school's two oversight accounts (`principal`,
        # `vice_principal`) joined the platform owner, the school admin and the two
        # people who do the work. A code comparison against any other name is a
        # comparison against a role the database cannot hold.
        assert vocab == {"super_admin", "admin_sekolah", "principal",
                         "vice_principal", "guru", "murid"}, vocab
        assert sc.role_mismatches(vocab) == []

    def test_without_a_constraint_there_is_nothing_to_judge(self, tmp_path):
        (tmp_path / "001.sql").write_text("CREATE TABLE t (id UUID);\n", encoding="utf-8")
        assert sc.role_vocabulary(tmp_path) == set()
        assert sc.role_mismatches(set(), tmp_path) == []


# ── the two directions of drift ─────────────────────────────────────────────

class TestStatementsThatCannotRun:
    """The one failure a name comparison is blind to: the file simply stops.

    `20260608_fix_rls_policies.sql` opened section 6 with
    `ALTER TABLE activation_codes …` and production has no such table — the app reads
    `registration_codes`. So its **first** statement failed and everything after it was
    never applied, including the `teacher_ai_keys.school_id` column and sixteen
    policies, while the file looked applied to anyone reading names. `001` had already
    met the same table and wrapped its own ALTER in `EXCEPTION WHEN undefined_table`:
    that guard is the difference between a migration that runs and one that cannot.
    """

    def test_a_statement_on_a_table_nothing_creates_is_reported(self, tmp_path):
        (tmp_path / "a.sql").write_text(
            "CREATE TABLE real_table (id UUID);\n"
            'CREATE POLICY "p" ON real_table FOR SELECT USING (true);\n', encoding="utf-8")
        (tmp_path / "b.sql").write_text(
            "ALTER TABLE ghost_table ENABLE ROW LEVEL SECURITY;\n", encoding="utf-8")
        found = sc.unrunnable(tmp_path)
        assert [f["name"] for f in found] == ["ghost_table"]
        assert found[0]["where"].startswith("b.sql:"), found[0]["where"]
        assert "ALTER TABLE ghost_table" in found[0]["statement"]

    def test_a_policy_on_a_table_nothing_creates_is_reported(self, tmp_path):
        (tmp_path / "a.sql").write_text(
            'CREATE POLICY "p" ON ghost_table FOR SELECT USING (true);\n', encoding="utf-8")
        assert [f["name"] for f in sc.unrunnable(tmp_path)] == ["ghost_table"]

    def test_the_guard_001_already_uses_makes_it_optional(self, tmp_path):
        (tmp_path / "a.sql").write_text(
            "DO $$ BEGIN\n"
            "  ALTER TABLE ghost_table ENABLE ROW LEVEL SECURITY;\n"
            "EXCEPTION WHEN undefined_table THEN NULL;\n"
            "END $$;\n", encoding="utf-8")
        assert sc.unrunnable(tmp_path) == []

    def test_a_table_another_file_creates_is_not_a_defect(self, tmp_path):
        (tmp_path / "b.sql").write_text(
            "ALTER TABLE late_table ADD COLUMN x INT;\n", encoding="utf-8")
        (tmp_path / "c.sql").write_text(
            "CREATE TABLE late_table (id UUID);\n", encoding="utf-8")
        assert sc.unrunnable(tmp_path) == []

    def test_a_table_in_someone_elses_schema_is_not_ours_to_create(self, tmp_path):
        (tmp_path / "a.sql").write_text(
            'CREATE POLICY "p" ON storage.objects FOR SELECT USING (true);\n',
            encoding="utf-8")
        assert sc.unrunnable(tmp_path) == []

    def test_a_table_named_only_in_a_comment_is_not_a_statement(self, tmp_path):
        (tmp_path / "a.sql").write_text(
            "-- ALTER TABLE ghost_table ENABLE ROW LEVEL SECURITY;\n", encoding="utf-8")
        assert sc.unrunnable(tmp_path) == []

    def test_a_guarded_table_is_optional_rather_than_pending(self, tmp_path):
        """The guard is the evidence. `--live` reads names and cannot tell a table
        waiting to be created from one a migration was written to tolerate, so it
        would report `activation_codes` as pending for ever."""
        (tmp_path / "b.sql").write_text(
            "DO $$ BEGIN\n  ALTER TABLE ghost_table ENABLE ROW LEVEL SECURITY;\n"
            "EXCEPTION WHEN undefined_table THEN NULL;\nEND $$;\n", encoding="utf-8")
        assert sc.optional_tables(tmp_path) == {"ghost_table"}

    def test_a_table_something_also_creates_is_not_optional(self, tmp_path):
        (tmp_path / "a.sql").write_text(
            "CREATE TABLE real_table (id UUID);\n"
            "DO $$ BEGIN\n  ALTER TABLE real_table ENABLE ROW LEVEL SECURITY;\n"
            "EXCEPTION WHEN undefined_table THEN NULL;\nEND $$;\n", encoding="utf-8")
        assert sc.optional_tables(tmp_path) == set()

    def test_this_repositorys_only_optional_table_is_the_legacy_one(self):
        assert sc.optional_tables() == {"activation_codes"}

    def test_live_reports_it_as_absent_by_design_not_as_pending(self, monkeypatch,
                                                                capsys):
        """The whole point: a `--live` run that is clean must say so."""
        monkeypatch.setattr(sc, "live_schema",
                            lambda: {t: set(c) for t, c in sc.schema_from_migrations().items()
                                     if t not in sc.optional_tables()})
        assert sc.main(["--live"]) == 0
        out = capsys.readouterr().out
        assert "pending migrations" not in out, out
        assert "absent by design" in out and "activation_codes" in out, out


class TestComparingWithTheApi:
    def test_declared_but_not_served_is_pending_not_a_failure(self):
        pending, undeclared = sc.live_differences(
            {"a": {"id"}, "b": {"id"}}, {"a": {"id", "extra"}})
        assert pending == ["table b"] and undeclared == ["a.extra"]

    def test_a_column_the_api_serves_and_no_file_creates_is_undeclared(self):
        pending, undeclared = sc.live_differences({"a": {"id"}}, {"a": {"id", "consent_at"}})
        assert pending == [] and undeclared == ["a.consent_at"]

    def test_nothing_missing_in_either_direction(self):
        assert sc.live_differences({"a": {"id"}}, {"a": {"id"}}) == ([], [])


class TestTheAppliedCheck:
    """`--require-applied`: the comparison above, as a *failure* instead of a report.

    `--live` prints a pending migration and exits 0 — which is what a report does, and
    a report is exactly where an unapplied migration sat while every gate stayed green
    and the page that reads the table rendered empty. The check is a separate mode for
    that reason: it is the one thing in this repository that answers "has the SQL this
    release carries actually been applied?" with a non-zero exit.
    """

    def test_a_declared_table_the_live_schema_lacks_is_a_failure(self, monkeypatch,
                                                                 capsys):
        declared = sc.schema_from_migrations()
        live = {t: set(cols) for t, cols in declared.items() if t != "exams"}
        monkeypatch.setattr(sc, "live_schema", lambda: live)
        assert sc.main(["--require-applied"]) == 1
        out = capsys.readouterr().out
        assert "unapplied migrations" in out and "  - table exams" in out, out

    def test_a_declared_column_the_live_schema_lacks_is_a_failure_too(self, monkeypatch,
                                                                      capsys):
        """A column is the quieter half of the same defect: the table resolves, so a
        page that selects `*` works and the one that names it renders empty."""
        live = {t: set(cols) for t, cols in sc.schema_from_migrations().items()}
        live["submissions"].discard("score")
        monkeypatch.setattr(sc, "live_schema", lambda: live)
        assert sc.main(["--require-applied"]) == 1
        out = capsys.readouterr().out
        assert "  - submissions.score" in out, out

    def test_the_count_is_the_number_of_gaps_and_the_fix_is_named(self, monkeypatch,
                                                                  capsys):
        live = {t: set(cols) for t, cols in sc.schema_from_migrations().items()}
        live.pop("exams")
        live["submissions"].discard("score")
        monkeypatch.setattr(sc, "live_schema", lambda: live)
        assert sc.main(["--require-applied"]) == 1
        out = capsys.readouterr().out
        assert "(unapplied migrations): 2" in out, out
        named = [ln for ln in out.splitlines() if ln.startswith("  - ")]
        assert len(named) == 2, (
            "every gap is named once — a count that disagrees with the list it heads "
            f"sends its reader to the wrong place: {out}")
        assert "deploy/apply_migration.py" in out, (
            "a refusal that does not say how to apply the migration is a number with "
            "no next step")

    def test_the_report_and_the_check_disagree_on_purpose(self, monkeypatch, capsys):
        """The whole change, in one test: the same database state is a *report* in
        `--live` (exit 0) and a *failure* in `--require-applied`."""
        declared = sc.schema_from_migrations()
        live = {t: set(cols) for t, cols in declared.items() if t != "exams"}
        monkeypatch.setattr(sc, "live_schema", lambda: live)
        assert sc.main(["--live"]) == 0
        assert "pending migrations" in capsys.readouterr().out
        assert sc.main(["--require-applied"]) == 1

    def test_a_live_schema_that_has_everything_passes(self, monkeypatch):
        live = {t: set(c) for t, c in sc.schema_from_migrations().items()}
        monkeypatch.setattr(sc, "live_schema", lambda: live)
        assert sc.main(["--require-applied"]) == 0

    def test_the_guarded_table_is_absent_by_design_and_not_a_gap(self, monkeypatch,
                                                                 capsys):
        """`activation_codes` is the one table a migration was written to tolerate,
        and a check that failed on it would be failing on the repository's own
        decision to keep the guard."""
        live = {t: set(c) for t, c in sc.schema_from_migrations().items()
                if t not in sc.optional_tables()}
        monkeypatch.setattr(sc, "live_schema", lambda: live)
        assert sc.main(["--require-applied"]) == 0
        out = capsys.readouterr().out
        assert "absent by design" in out and "activation_codes" in out, out

    def test_the_other_direction_is_reported_and_not_failed(self, monkeypatch, capsys):
        """A column production has and no file declares is `--live`'s failure. This
        mode asks one question — has our SQL been applied — and a release must not be
        refused because the database is *ahead* of it."""
        live = {t: set(c) for t, c in sc.schema_from_migrations().items()}
        live["hand_added_in_the_editor"] = {"id"}
        monkeypatch.setattr(sc, "live_schema", lambda: live)
        assert sc.main(["--require-applied"]) == 0
        out = capsys.readouterr().out
        assert "hand_added_in_the_editor" in out, out
        assert "no file here declares" in out, out

    def test_no_credentials_is_two_and_not_a_finding(self, monkeypatch, capsys):
        """A box that cannot ask must never read as "the schema is behind": that is
        how a missing credential becomes a refused release."""
        monkeypatch.setattr(sc, "live_schema", lambda: None)
        assert sc.main(["--require-applied"]) == 2
        out = capsys.readouterr().out
        assert "cannot measure" in out and "Nothing was judged" in out, out


class TestACheckThatCannotReachTheApi:
    """Exit 2 is the contract for "could not measure", and the network is the loudest
    way to arrive there. Every case below used to leave `live_schema()` as a traceback
    — the caller saw `exit 1`, the code this check reserves for *a migration was never
    applied* — so a laptop with no DNS, a rotated key, or a captive portal that answers
    a login page all read as a schema gap. A gate whose failure message depends on
    whether its network is up is a gate people learn to ignore, and the one failure it
    is meant to catch is the quiet one.
    """

    @pytest.fixture
    def box(self, monkeypatch):
        monkeypatch.setenv("SUPABASE_URL", "https://test.supabase.co")
        monkeypatch.setenv("SUPABASE_SERVICE_KEY", "not-a-real-key")
        return monkeypatch

    def test_a_host_that_does_not_resolve_is_two_and_names_the_cause(self, box, capsys):
        import requests

        def refuse(*_a, **_k):
            raise requests.exceptions.ConnectionError(
                "HTTPSConnectionPool(host='test.supabase.co', port=443): "
                "Name or service not known")

        box.setattr(requests, "get", refuse)
        assert sc.main(["--require-applied"]) == 2
        out = capsys.readouterr().out
        assert "unapplied migrations" not in out, (
            f"a box that cannot ask must not report a gap: {out}")
        assert "cannot measure" in out, out
        assert "did not answer" in out and "ConnectionError" in out, (
            f"the cause is the actionable half of the sentence: {out}")
        assert "not-a-real-key" not in out, "the key must not reach the output"

    def test_a_key_the_api_rejects_is_cannot_measure_not_every_table_missing(
            self, box, capsys):
        """A 401 has no definitions. Read as a schema, that is an empty database and
        every declared table "unapplied" — a false alarm over the whole repository in
        the situation where the check is least able to be believed."""
        import requests

        class Unauthorised:
            status_code = 401

            def raise_for_status(self):
                raise requests.exceptions.HTTPError("401 Client Error: Unauthorized")

            def json(self):                             # pragma: no cover - never reached
                return {"definitions": {}}

        box.setattr(requests, "get", lambda *_a, **_k: Unauthorised())
        assert sc.main(["--require-applied"]) == 2
        out = capsys.readouterr().out
        assert "unapplied migrations" not in out, out
        assert "HTTPError" in out and "cannot measure" in out, out

    def test_a_login_page_instead_of_json_is_cannot_measure(self, box, capsys):
        class Html:
            def raise_for_status(self):
                return None

            def json(self):
                raise ValueError("Expecting value: line 1 column 1 (char 0)")

        box.setattr(__import__("requests"), "get", lambda *_a, **_k: Html())
        assert sc.main(["--require-applied"]) == 2
        out = capsys.readouterr().out
        assert "cannot measure" in out and "ValueError" in out, out

    def test_live_that_could_not_ask_is_not_a_pass_offline(self, box, capsys):
        """`--live` exits 0 when there is no credential to ask with — correct, it is a
        report. With a credential set and no answer, "OK (offline)" would be a pass
        invented out of a failed measurement."""
        import requests

        box.setattr(requests, "get", lambda *_a, **_k: (_ for _ in ()).throw(
            requests.exceptions.ReadTimeout("read timed out")))
        assert sc.main(["--live"]) == 2
        out = capsys.readouterr().out
        assert "OK (offline)" not in out and "ReadTimeout" in out, out

    def test_an_answer_clears_the_previous_failure(self, box, monkeypatch):
        """The reason lives in one place, so a stale sentence must not outlive the
        failure that wrote it."""
        import requests

        box.setattr(requests, "get", lambda *_a, **_k: (_ for _ in ()).throw(
            requests.exceptions.ConnectionError("down")))
        assert sc.live_schema() is None and sc.LIVE_ERROR

        class Answer:
            def raise_for_status(self):
                return None

            def json(self):
                return {"definitions": {"a": {"properties": {"id": {}}}}}

        box.setattr(requests, "get", lambda *_a, **_k: Answer())
        assert sc.live_schema() == {"a": {"id"}}
        assert sc.LIVE_ERROR == "", sc.LIVE_ERROR


# ── the repository as it stands ─────────────────────────────────────────────

class TestThisRepositoryPasses:
    def test_no_table_or_column_the_code_names_is_unaccounted_for(self):
        found = sc.findings(sc.schema_from_migrations(), sc.references())
        assert found == [], (
            "these are named by the code and created by no SQL file here; at runtime "
            f"PostgREST refuses the request and a `try/except` renders an empty page: {found}")

    def test_no_policy_needs_no_session_and_no_view_skips_rls(self):
        found = sc.open_policies()
        assert found == [], (
            "the anon key is public, so a policy these describe is readable (or "
            f"writable) by anyone: {[(f['kind'], f['name']) for f in found]}")

    def test_the_answer_key_policy_is_gone(self):
        names = {f["name"] for f in sc.open_policies()}
        assert "exams.exams_select_active" not in names
        sql = "\n".join(p.read_text(encoding="utf-8") for p in sc.sql_files())
        assert 'DROP POLICY IF EXISTS "exams_select_active" ON exams;' in sql, (
            "the drop is what closes it; the check reads state, so removing the drop "
            "brings the answer key back for the anonymous caller")

    def test_the_two_views_run_as_the_caller(self):
        sql = "\n".join(p.read_text(encoding="utf-8") for p in sc.sql_files())
        for view in ("active_school_years", "class_student_counts"):
            assert f"ALTER VIEW {view} SET (security_invoker = true);" in sql, view

    def test_the_only_optional_table_is_named_as_such(self):
        assert sc.optional_tables() == {"activation_codes"}, (
            "a second guarded table has to be a deliberate edit here, or the `--live` "
            "report stops distinguishing 'waiting' from 'optional'")

    def test_no_migration_stops_at_a_table_that_does_not_exist(self):
        found = sc.unrunnable()
        assert found == [], (
            "a statement that fails takes the rest of its file with it, so every "
            f"migration after that line is silently unapplied: {found}")

    def test_every_column_a_profiles_embed_names_really_exists(self):
        """An embed is a query the database answers, so a name it invents is a 500.

        This guard used to say the stronger, narrower thing — ``profiles`` has no
        ``email`` at all, so a ``profiles!inner(email)`` embed "cannot come back".
        Migration 040 made that untrue on purpose: the address is now mirrored onto
        ``profiles`` so a school's own sheet can be built in one query instead of
        paging ``auth.admin.list_users()`` at fifty accounts a page. The credential
        still lives in ``auth.users`` — the mirror is derived — but a guard that
        forbids the column outright would now forbid the feature.

        What survives, and is what the guard was actually protecting, is that every
        column an embed names is one this repository declares: the embed may not
        guess. A name that no migration creates is a PostgREST error at runtime, in
        whichever page happens to make the call.
        """
        declared = sc.schema_from_migrations().get("profiles", set())
        assert "email" in declared, (
            "the mirror is gone: `app/services/account_emails.py` writes it and every "
            "school's account sheet reads it")
        sql = "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "app").rglob("*.py"))
        for line in sql.splitlines():
            if "profiles!" not in line:
                continue
            for named in re.findall(r"profiles![a-z]*\(([^)]*)\)", line):
                for column in (c.strip() for c in named.split(",") if c.strip()):
                    assert column in declared, (
                        f"a profiles embed names a column no migration creates: "
                        f"{column} in {line.strip()}")


# ── the check bites ─────────────────────────────────────────────────────────

class TestInjectedDefectsAreCaught:
    """Each fix is removed in a copy of the real tree and the verdict must change.

    Without this the suite proves only that the check passes, not that it can fail —
    and a check that cannot fail is a check nobody reads.
    """

    def _tree(self, tmp_path):
        dest = tmp_path / "supabase"
        shutil.copytree(ROOT / "supabase", dest)
        return dest

    def _run(self, tree):
        return sc.open_policies(tree), sc.schema_from_migrations(tree)

    def test_removing_the_answer_key_drop_brings_the_finding_back(self, tmp_path):
        tree = self._tree(tmp_path)
        m28 = tree / "migrations" / "028_rbac_least_privilege.sql"
        m28.write_text(m28.read_text(encoding="utf-8").replace(
            'DROP POLICY IF EXISTS "exams_select_active" ON exams;\n', ""), encoding="utf-8")
        open_pols, _ = self._run(tree)
        assert "exams.exams_select_active" in {f["name"] for f in open_pols}

    def test_removing_the_view_invoker_switch_brings_the_finding_back(self, tmp_path):
        tree = self._tree(tmp_path)
        m28 = tree / "migrations" / "028_rbac_least_privilege.sql"
        m28.write_text(m28.read_text(encoding="utf-8").replace(
            "ALTER VIEW active_school_years SET (security_invoker = true);\n", ""), encoding="utf-8")
        open_pols, _ = self._run(tree)
        assert "active_school_years" in {f["name"] for f in open_pols}

    def test_unguarding_the_legacy_table_statement_brings_the_finding_back(self, tmp_path):
        """Exactly the defect the file shipped with, put back verbatim."""
        tree = self._tree(tmp_path)
        m = tree / "migrations" / "20260608_fix_rls_policies.sql"
        m.write_text(m.read_text(encoding="utf-8").replace(
            "DO $$ BEGIN\n  ALTER TABLE activation_codes ENABLE ROW LEVEL SECURITY;",
            "ALTER TABLE activation_codes ENABLE ROW LEVEL SECURITY;\n"
            "DO $$ BEGIN\n  ALTER TABLE activation_codes ENABLE ROW LEVEL SECURITY;"),
            encoding="utf-8")
        assert [f["name"] for f in sc.unrunnable(tree)] == ["activation_codes"]

    def test_removing_the_drift_migration_brings_the_columns_back(self, tmp_path):
        tree = self._tree(tmp_path)
        (tree / "migrations" / "027_schema_contract_drift.sql").unlink()
        _, schema = self._run(tree)
        assert "consent_at" not in schema.get("profiles", set())
        assert "demo_settings" not in schema.get("school_settings", set())

    def test_a_wide_open_policy_added_to_a_migration_is_reported(self, tmp_path):
        tree = self._tree(tmp_path)
        (tree / "migrations" / "099_regression.sql").write_text(
            'CREATE POLICY "submissions_select_all" ON submissions FOR SELECT USING (true);\n',
            encoding="utf-8")
        open_pols, _ = self._run(tree)
        assert "submissions.submissions_select_all" in {f["name"] for f in open_pols}

    def test_reading_only_the_migrations_brings_the_72_names_back(self, monkeypatch, tmp_path):
        """The first honest run of this check reported 72 real columns as missing,
        because the base tables live in `schema.sql` and the AI tables in
        `_COMPLETE_SETUP.sql` — neither of them in `migrations/`."""
        monkeypatch.setattr(sc, "SQL_SOURCES", (sc.MIGRATIONS / "_RUN_ALL_AT_ONCE.sql",))
        found = sc.findings(sc.schema_from_migrations(), sc.references())
        assert any(f["name"] == "answer_key" and f["owner"] == "exams" for f in found), (
            "with only the migrations read, `exams.answer_key` should look absent — the "
            f"injection that reproduces the original defect; found {len(found)} names")

    def test_dropping_a_source_file_is_visible_in_the_verdict(self, monkeypatch, tmp_path):
        tree = self._tree(tmp_path)
        (tree / "schema.sql").unlink()
        real = sc.SQL_SOURCES
        monkeypatch.setattr(sc, "SQL_SOURCES", tuple(
            p for p in real if p.name != "schema.sql"))
        _, schema = self._run(tree)
        assert "full_name" not in schema.get("profiles", set()), (
            "schema.sql declares the base columns; without it they must read as absent")


# ── the live probe ──────────────────────────────────────────────────────────

class TestAskingTheApiWithAPublicKey:
    def test_every_key_a_browser_can_hold_is_probed(self):
        """The legacy anon JWT and the newer publishable key are both in circulation,
        and both answered the same eight objects — probing one would have missed
        whichever page embeds the other."""
        assert set(sc.PUBLIC_KEYS) == {"SUPABASE_ANON_KEY", "SUPABASE_PUBLISHABLE_KEY"}

    def test_nothing_is_public_by_design_yet(self):
        """Every page is rendered server-side with the service key, so no object needs
        to answer without a session. A name added here is a claim that data is public,
        and this pin is what makes that a deliberate edit."""
        assert sc.PUBLIC_BY_DESIGN == frozenset()

    def test_without_credentials_it_says_so_instead_of_passing(self, monkeypatch):
        monkeypatch.delenv("SUPABASE_URL", raising=False)
        monkeypatch.delenv("SUPABASE_ANON_KEY", raising=False)
        monkeypatch.delenv("SUPABASE_PUBLISHABLE_KEY", raising=False)
        assert sc.probe_anon() is None, "an unanswerable probe must not read as clean"

    def test_the_catalogue_does_not_come_from_the_public_key(self):
        """Asked with the anon key, `/rest/v1/` answers 401 "Only the `service_role`
        API key can be used for this endpoint" — the first version read it with the
        anon key, got no definitions at all, and reported `0 of 0 objects` as OK."""
        source = pathlib.Path(sc.__file__).read_text(encoding="utf-8")
        body = source[source.index("def probe_anon"):]
        body = body[:body.index("def main")]
        assert "live_schema()" in body, "the catalogue must come from the service key"
        assert "requests" in body

    def test_the_probe_never_writes(self):
        source = pathlib.Path(sc.__file__).read_text(encoding="utf-8")
        body = source[source.index("def probe_anon"):]
        body = body[:body.index("def main")]
        assert "requests.post" not in body, (
            "a POST probe cannot know which tables default every column, and on one of "
            "those it creates a row in production")


# ── the numbers on the files ────────────────────────────────────────────────

class TestTwoFilesNeverClaimOneNumber:
    """`064_membership_closure_canonical.sql` and `064_seb_door_refusals.sql` both
    claimed 064 on `main`, and nothing failed: each file applied cleanly on its own,
    the offline contract was happy, and the release shipped. What was broken was the
    *name* — every sentence about migration 064, the ledger's file stem, the comment in
    a service, the heading in `docs/RBAC.md` — and, later, the apply tool, which reads
    the directory in name order and would run whichever the sort put first.

    The numbers are read from the file names because that is what orders them. The five
    pairs that predate this rule are recorded rather than repaired (the ledger keys a
    record by the file's stem, so renumbering an applied file orphans its record), and
    the pins below are the two directions that matter: the table may not describe a
    number this tree has stopped sharing, and the tree may not share a number the table
    does not describe.
    """

    def _write(self, tmp_path, *names):
        for name in names:
            (tmp_path / name).write_text("", encoding="utf-8")
        return sorted(tmp_path.glob("*.sql"))

    def test_two_files_on_one_number_are_a_finding(self, tmp_path):
        files = self._write(tmp_path, "064_membership_closure_canonical.sql",
                            "064_seb_door_refusals.sql")
        found = sc.migration_number_findings(files)
        assert [f["kind"] for f in found] == ["migration number"]
        assert found[0]["name"] == "064"
        assert "064_seb_door_refusals.sql" in found[0]["where"]
        assert "064_membership_closure_canonical.sql" in found[0]["where"]

    def test_one_file_on_a_number_is_clean(self, tmp_path):
        assert sc.migration_number_findings(self._write(tmp_path, "064_seb_door_refusals.sql")) == []

    def test_a_dated_name_claims_no_number(self, tmp_path):
        """Two files from one day are not two files from one migration: `20260608`
        is read as an eight-digit date because that is what it is, and the pair shares
        it legitimately."""
        files = self._write(tmp_path, "20260608_fix_rls_policies.sql",
                            "20260608_usage_tracking.sql")
        assert [sc.migration_number(p) for p in files] == [None, None]
        assert sc.migration_number_findings(files) == []

    def test_a_prefix_that_is_not_a_sequence_number_is_a_finding(self, tmp_path):
        """It reads as 064 to a person and as nothing at all to a sort, which is the
        worst of both: the file moves in the order somebody typed and no other
        sentence in the tree can name it."""
        found = sc.migration_number_findings(self._write(tmp_path, "0640_seb.sql"))
        assert [f["kind"] for f in found] == ["migration name"]
        assert found[0]["name"] == "0640_seb.sql"

    def test_a_name_with_no_numeric_prefix_is_not_this_checks_business(self, tmp_path):
        """`combined_021_024_RUN_ME.sql` claims three numbers it does not own and
        `_RUN_ALL_AT_ONCE.sql` claims one file's worth of everything; neither orders
        anything, so neither is a migration number."""
        files = self._write(tmp_path, "combined_021_024_RUN_ME.sql", "_RUN_ALL_AT_ONCE.sql",
                            "schema.sql")
        assert sc.migration_number_findings(files) == []

    def test_a_third_file_on_a_recorded_pair_is_still_a_finding(self, tmp_path):
        """The pairs are frozen, not opened: a number already shared by two files may
        be left alone and never extended."""
        files = self._write(tmp_path, "001_initial_schema.sql",
                            "001_enable_rls_and_policies.sql", "001_third.sql")
        found = sc.migration_number_findings(files)
        assert [f["name"] for f in found] == ["001"]
        assert "001_third.sql" in found[0]["where"]

    def test_a_recorded_pair_on_its_own_is_a_finding_off_the_recorded_names(self, tmp_path):
        """Two files that share a number are judged by *which* files they are: a fresh
        pair on 001 — two names the table never recorded — is a collision even though
        the number is in the table. Without that direction a pair could be renamed
        into existence, which is how this would quietly start allowing new ones."""
        files = self._write(tmp_path, "001_initial_schema.sql", "001_something_else.sql")
        assert [f["name"] for f in sc.migration_number_findings(files)] == ["001"]

    def _shared(self):
        """{number: {names}} for every number more than one file in the real tree claims."""
        claims: dict[int, list[str]] = {}
        for path in sc.sql_files():
            number = sc.migration_number(path)
            if number is not None:
                claims.setdefault(number, []).append(pathlib.Path(path).name)
        return {n: set(names) for n, names in claims.items() if len(names) > 1}

    def test_the_recorded_pairs_are_exactly_the_ones_this_tree_shares(self):
        """Both directions, so the table cannot drift: a repaired pair has to come out
        of it, and (with the finding above) a new pair cannot be kept quiet by putting
        it in."""
        shared = self._shared()
        assert set(shared) == set(sc.LEGACY_SHARED_NUMBERS), (
            "the recorded pairs and the pairs this tree actually shares have diverged")
        for number, names in shared.items():
            assert names == set(sc.LEGACY_SHARED_NUMBERS[number]), (
                f"{number} is now claimed by {sorted(names)}, not by "
                f"{sorted(sc.LEGACY_SHARED_NUMBERS[number])}")
        assert len(sc.LEGACY_SHARED_NUMBERS) == 5, (
            "five pairs predate the rule. A sixth is a decision, not bookkeeping: it "
            "says two files may share a number here, which is the defect this check "
            "exists for")

    def test_the_dated_allowance_is_exactly_the_dated_names_this_tree_carries(self):
        """Named one by one rather than skipped by shape, so a *new* file with an
        eight-digit prefix fails instead of walking through a pattern."""
        present = {pathlib.Path(p).name for p in sc.sql_files()
                   if pathlib.Path(p).name[:1].isdigit() and sc.migration_number(p) is None}
        assert present == set(sc.DATED_LEGACY), (
            "the dated names in the tree and the allowance do not agree")

    def test_this_repository_is_clean(self):
        assert sc.migration_number_findings(sc.sql_files()) == []

    def test_the_verdict_is_a_refusal(self, monkeypatch, tmp_path, capsys):
        """The finding has to leave as exit 1 through `main`, or it is a report.

        One injected file whose number is free is not enough — a single claim is not a
        collision — so two are added, and everything else the tool reads is still the
        real tree: the verdict has to come from the numbers, not from a defect the test
        introduced beside them.
        """
        for name in ("064_membership_closure_canonical.sql", "064_seb_door_refusals.sql"):
            (tmp_path / name).write_text("", encoding="utf-8")
        real = sc.sql_files
        monkeypatch.setattr(sc, "sql_files",
                            lambda directory=None: real(directory) + sorted(tmp_path.glob("*.sql")))
        assert sc.main([]) == 1
        out = capsys.readouterr().out
        assert "migration number `064`" in out, out
        assert "1 migration naming finding(s)" in out, (
            "the count is printed whether or not it is zero, so a clean run says what "
            "it looked at")


# ── wiring ──────────────────────────────────────────────────────────────────

class TestTheGateRunsIt:
    def test_no_printed_string_needs_a_console_that_can_encode_it(self):
        """Every branch, not only the one this box reaches.

        The subprocess test below runs the check on a *clean* tree, so it exercises only
        the success line — and the sentences that matter most are the ones printed when
        something is wrong, on the box in the school, with no `PYTHONIOENCODING`. An em
        dash in a `print` is a `UnicodeEncodeError` there: the gate reads a traceback
        instead of the finding, and the reader is handed a stack trace where the fix was.
        This walks the tool's own source instead, so a new sentence is covered the
        moment it is written. (Found by the migration-number guard's own sentence, which
        shipped with two em dashes and a clean-tree test that could not see them.)
        """
        source = pathlib.Path(sc.__file__).read_text(encoding="utf-8")
        printed: list[str] = []
        for node in ast.walk(ast.parse(source)):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "print"):
                printed += [part.value for part in ast.walk(node)
                            if isinstance(part, ast.Constant)
                            and isinstance(part.value, str)]
        assert printed, "no printed strings were read at all"
        offenders = sorted({text for text in printed if not text.isascii()})
        assert not offenders, (
            "a printed string needs a console that can encode it, and the gate does not "
            f"set one: {offenders}")

    def test_its_output_survives_a_console_that_is_not_utf8(self):
        """The VPS gate runs this with no PYTHONIOENCODING, so an em dash in a
        *printed* string is a UnicodeEncodeError on a cp1252 box — the tool would
        die and the gate would read that as a finding and refuse the release."""
        env = {**os.environ, "PYTHONIOENCODING": "ascii"}
        proc = subprocess.run(
            [sys.executable, str(ROOT / "deploy" / "schema_contract.py")],
            capture_output=True, env=env, cwd=str(ROOT), timeout=300)
        assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-2000:]
        assert b"Traceback" not in proc.stderr, proc.stderr[-2000:]

    def test_the_hook_fires_on_python_and_sql_too(self):
        hook = (ROOT / "deploy" / "git-hooks" / "pre-commit").read_text(encoding="utf-8")
        assert "app/.*\\.py" in hook and "supabase/.*\\.sql" in hook, (
            "the schema contract reads both, so a commit touching either must run the gate")

    def test_the_theme_gate_runs_the_contract_and_stops_on_a_finding(self):
        gate = (ROOT / "deploy" / "theme_gate.sh").read_text(encoding="utf-8")
        assert "deploy/schema_contract.py" in gate
        assert "SCHEMA_RC" in gate
        assert 'if [ "$SCHEMA_RC" -eq 1 ]' in gate, "exit 1 must refuse the release"
        assert "exit 1" in gate
        index = gate.index("SCHEMA_OUT=")
        tail = gate[index:]
        assert 'if [ "$SCHEMA_RC" -eq 1 ]' in tail[:400], "the verdict must be read right there"

    # The applied half: the same question asked of the live schema rather than of the
    # files, which is the only one of the two that can see a migration the database
    # never got. Read out of the gate's own markers so a reordering cannot quietly
    # leave it after the gate has already said OK.
    def _applied_block(self) -> str:
        gate = (ROOT / "deploy" / "theme_gate.sh").read_text(encoding="utf-8")
        start = gate.index("# applied_check:start")
        return gate[start:gate.index("# applied_check:end")]

    def test_the_theme_gate_asks_whether_our_sql_has_been_applied(self):
        block = self._applied_block()
        assert '--require-applied' in block, (
            "the live-schema check is run without the mode that fails, so an "
            "unapplied migration stays a line in a report")
        assert '"$REPO/deploy/schema_contract.py"' in block, (
            "the checker may not be the one installed somewhere else")
        assert 'if [ "$APPLIED_RC" -eq 1 ]' in block[:600], (
            "the verdict must be read right there")
        assert "exit 1" in block, "a declared object the database lacks must refuse the release"
        assert "apply_migration.py" in block, "the refusal has to name the fix"

    def test_the_applied_check_runs_before_the_gate_can_say_ok(self):
        gate = (ROOT / "deploy" / "theme_gate.sh").read_text(encoding="utf-8")
        assert gate.index("SCHEMA_OUT=") < gate.index("APPLIED_OUT="), (
            "the offline half runs first, so the applied half is what a release that "
            "passes has already been held against")
        assert gate.index("APPLIED_OUT=") < gate.index("theme gate: OK —"), (
            "the gate says OK before asking the live schema, so an unapplied migration "
            "is never looked at on the path that matters")

    def test_the_ok_line_only_claims_the_applied_half_when_it_was_asked(self):
        """A run with no credentials must not say the live schema was checked.

        The gate's success line is what the deploy logs, and a box that never asked the
        database may not report it as agreeing — the same defect as a page showing a
        number it never read.
        """
        gate = (ROOT / "deploy" / "theme_gate.sh").read_text(encoding="utf-8")
        ok = [line for line in gate.splitlines() if "theme gate: OK —" in line]
        assert len(ok) == 1, "the success line is not where this test looks for it"
        assert "${APPLIED_CLAIM}" in ok[0], (
            "the success line claims the live schema agrees whether or not anybody "
            "asked it")
        block = self._applied_block()
        assert 'APPLIED_CLAIM=""' in block, (
            "the claim has to default to nothing, so 'could not measure' claims nothing")
        at = block.index('if [ "$APPLIED_RC" -eq 0 ]')
        assert "APPLIED_CLAIM=\", and every table" in block[at:], (
            "the claim is set somewhere other than the branch that ran the check")

    def test_a_box_that_cannot_ask_the_live_schema_does_not_refuse_the_release(self):
        """Exit 2 out of the tool must not become this gate's exit 2.

        The deploy reads a theme gate exit 2 as "this is not a release to ship" and
        rolls it back and quarantines it, so a laptop with no `.env`, or one Supabase
        call that timed out, would take a good release down — which is the rule every
        gate here follows about "could not measure".
        """
        block = self._applied_block()
        at = block.index('if [ "$APPLIED_RC" -eq 2 ]')
        branch = block[at:]
        assert "exit" not in branch, (
            "a box that cannot ask the live schema takes a release down with it")
        assert "NOT asked" in branch, (
            "a gate that cannot answer has to say so, or the gap it did not look for "
            "reads as a gap that is not there")

    @pytest.mark.skipif(shutil.which("bash") is None, reason="needs a bash to run the gate")
    def test_the_applied_block_refuses_on_a_gap_and_carries_on_when_it_cannot_ask(
            self, tmp_path):
        """The branches above, run — the one thing a source assertion cannot show."""
        stub = tmp_path / "stub"
        block = self._applied_block()
        program = (
            "set -uo pipefail\n"
            f'REPO="{tmp_path}"\n'
            f'PY="{stub}"\n'
            + block + "\necho REACHED\n")

        def run(rc: int, out: str):
            stub.write_text(f"#!/usr/bin/env bash\ncat <<'EOF'\n{out}\nEOF\nexit {rc}\n",
                            encoding="utf-8")
            stub.chmod(0o755)
            return subprocess.run([shutil.which("bash") or "bash", "-c", program], capture_output=True,
                                  text=True, encoding="utf-8", errors="replace")

        gap = run(1, "declared here but not in the live schema (unapplied migrations): 1\n"
                     "  - table school_membership_request\n")
        assert gap.returncode == 1, gap.stdout + gap.stderr
        assert "REACHED" not in gap.stdout, "the gate refused the release and ran on"
        assert "school_membership_request" in gap.stderr, gap.stderr

        cannot = run(2, "schema contract: cannot measure  -  set SUPABASE_URL and "
                        "SUPABASE_SERVICE_KEY (or put them in .env)")
        assert cannot.returncode == 0, cannot.stdout + cannot.stderr
        assert "REACHED" in cannot.stdout, (
            "a box that cannot ask the live schema stopped a release it never judged")
        assert "NOT asked" in cannot.stderr, cannot.stderr

        clean = run(0, "schema contract: OK  -  every table and column this repository "
                       "declares is in the live schema (78 object(s) served)")
        assert clean.returncode == 0 and "REACHED" in clean.stdout, clean.stdout + clean.stderr


def test_json_projection_checks_the_column_instead_of_the_alias_or_path():
    references = []
    sc.columns_of("id,automatic_reason:answers->>_auto_submit_reason", "submissions", references)
    assert [reference["name"] for reference in references] == ["id", "answers"]
