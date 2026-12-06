from dataclasses import replace

import pytest

from app.services.scanmeet_class_policy import (
    Classroom,
    Member,
    admission_role,
    can_manage_schedule,
    can_schedule,
)

ROOM = Classroom("school-a", "class-a", "host-a")
TEACHER = Member("host-a", "guru", "school-a")
ADMIN = Member("school-admin", "admin_sekolah", "school-a")
PLATFORM_ADMIN = Member("platform-admin", "super_admin", None)
PUPIL = Member("pupil", "murid", "school-a", "class-a")


@pytest.mark.parametrize(
    "actor",
    [PUPIL, PLATFORM_ADMIN, replace(TEACHER, school_id="school-b"),
     replace(ADMIN, school_id=None), replace(ADMIN, id="")],
)
def test_scope_never_expands_when_assignment_bit_is_true(actor):
    assert not can_schedule(actor, ROOM.school_id, assigned_to_class=True)
    assert not can_manage_schedule(actor, ROOM, assigned_to_class=True)


def test_teacher_assignment_and_room_ownership_are_distinct():
    assert not can_schedule(TEACHER, ROOM.school_id)
    assert can_schedule(TEACHER, ROOM.school_id, assigned_to_class=True)
    assert can_manage_schedule(TEACHER, ROOM, assigned_to_class=True)
    assert not can_manage_schedule(replace(TEACHER, id="other"), ROOM, assigned_to_class=True)
    assert admission_role(TEACHER, ROOM, assigned_to_class=True) == "host"
    assert admission_role(TEACHER, ROOM) is None


def test_school_admin_manages_schedule_but_cannot_silently_join():
    assert can_manage_schedule(ADMIN, ROOM)
    assert admission_role(ADMIN, ROOM, approved_in_lobby=True) is None
    assert admission_role(ADMIN, ROOM, invited=True) == "lobby"
    assert admission_role(ADMIN, ROOM, invited=True, approved_in_lobby=True) == "participant"
    assert admission_role(ADMIN, replace(ROOM, host_id=ADMIN.id)) == "host"


def test_platform_admin_has_no_school_media_override():
    assert admission_role(PLATFORM_ADMIN, ROOM, approved_in_lobby=True) is None
    assert admission_role(PLATFORM_ADMIN, ROOM, invited=True) == "lobby"
    assert admission_role(PLATFORM_ADMIN, ROOM, invited=True, approved_in_lobby=True) == "participant"
    assert admission_role(PLATFORM_ADMIN, replace(ROOM, host_id=PLATFORM_ADMIN.id)) is None


def test_class_members_require_lobby_approval():
    assert admission_role(PUPIL, ROOM) == "lobby"
    assert admission_role(PUPIL, ROOM, approved_in_lobby=True) == "participant"


@pytest.mark.parametrize(
    "actor",
    [replace(PUPIL, class_id="other"), replace(PUPIL, school_id="other"),
     replace(PUPIL, school_id=None), replace(ADMIN, school_id="other"),
     replace(TEACHER, role="guest"), replace(TEACHER, id="")],
)
def test_invitation_and_even_stale_lobby_approval_cannot_override_scope(actor):
    assert admission_role(actor, ROOM, invited=True, approved_in_lobby=True) is None


def test_host_identity_alone_is_not_authority():
    assert admission_role(replace(TEACHER, school_id="other"), ROOM, assigned_to_class=True) is None
    assert admission_role(replace(PUPIL, id=ROOM.host_id), ROOM) == "lobby"


def test_staff_room_never_accepts_pupils_or_uninvited_platform_staff():
    room = replace(ROOM, kind="staff", class_id=None)
    assert admission_role(TEACHER, room) == "host"
    assert admission_role(replace(ADMIN, role="principal"), room) == "lobby"
    assert admission_role(PUPIL, room, invited=True, approved_in_lobby=True) is None
    assert admission_role(PLATFORM_ADMIN, room) is None


def test_school_assembly_requires_a_delegated_teacher_host_and_own_school():
    room = replace(ROOM, kind="school", class_id=None)
    assert admission_role(TEACHER, room) == "lobby"
    assert admission_role(TEACHER, replace(room, staff_authorized=True)) == "host"
    assert admission_role(PUPIL, room, approved_in_lobby=True) == "participant"
    assert admission_role(replace(PUPIL, school_id="school-b"), room, invited=True) is None


def test_student_discussions_are_invite_only_with_staff_approval():
    room = replace(ROOM, kind="student", class_id=None, staff_authorized=True)
    assert admission_role(TEACHER, room) == "host"
    assert admission_role(PUPIL, room) is None
    assert admission_role(PUPIL, room, invited=True) == "lobby"
    assert admission_role(PUPIL, replace(room, staff_authorized=False), invited=True) is None
    assert admission_role(PUPIL, replace(room, host_id=PUPIL.id), invited=True) == "lobby"


def test_no_ordinary_admission_can_make_a_public_seminar_speaker():
    room = replace(ROOM, kind="seminar", class_id=None, staff_authorized=True)
    assert admission_role(TEACHER, room) == "host"
    assert admission_role(PUPIL, room, invited=True, approved_in_lobby=True) is None
    assert admission_role(PLATFORM_ADMIN, room, invited=True, approved_in_lobby=True) is None


def test_cohost_requires_explicit_invited_and_admitted_same_school_staff():
    colleague = replace(TEACHER, id="colleague")
    assert admission_role(colleague, ROOM, invited=True, cohost_granted=True) == "lobby"
    assert admission_role(colleague, ROOM, invited=True, approved_in_lobby=True,
                          cohost_granted=True) == "cohost"
    assert admission_role(colleague, ROOM, approved_in_lobby=True, cohost_granted=True) is None
    assert admission_role(PLATFORM_ADMIN, ROOM, invited=True, approved_in_lobby=True,
                          cohost_granted=True) == "participant"
    assert admission_role(PUPIL, ROOM, invited=True, approved_in_lobby=True,
                          cohost_granted=True) == "participant"
    assert not can_manage_schedule(colleague, ROOM, assigned_to_class=True)
