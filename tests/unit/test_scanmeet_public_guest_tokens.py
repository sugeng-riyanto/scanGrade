import pytest

from app.services.scanmeet_public_guest_tokens import guest_digest, new_guest_token, normalize_guest_email

KEY = b"x" * 32
EVENT = "e70a6774-cb22-4c4f-8819-9935069c3072"
OTHER = "f49dafc4-b3b9-4881-9333-1fd0d613eac0"


def test_guest_email_preserves_mailbox_case_and_normalizes_domain():
    assert normalize_guest_email(" Parent+PTA@Example.TEST ") == "Parent+PTA@example.test"
    assert guest_digest(KEY, room_id=EVENT, purpose="email", value="parent@example.test") == guest_digest(
        KEY, room_id=EVENT, purpose="email", value="Parent@Example.TEST")


@pytest.mark.parametrize("raw", ["no-address", "@example.test", "p@localhost",
                                 "a..b@example.test", "x@-domain.test",
                                 "x@example.test\r\nBcc: hidden@example.test",
                                 "person <p@example.test>", "one@example.test,two@example.test"])
def test_guest_accepts_one_email_address_not_header_fields(raw):
    with pytest.raises(ValueError):
        normalize_guest_email(raw)


def test_magic_link_and_session_have_separate_room_bound_digests():
    token = new_guest_token()
    assert len(token) == 43 and token != new_guest_token()
    verify = guest_digest(KEY, room_id=EVENT, purpose="verification", value=token)
    assert len(verify) == 64 and token not in verify
    assert verify != guest_digest(KEY, room_id=EVENT, purpose="session", value=token)
    assert verify != guest_digest(KEY, room_id=OTHER, purpose="verification", value=token)


@pytest.mark.parametrize("room,purpose,value", [(EVENT, "session", "1234"),
    (EVENT, "verification", "x" * 42), (EVENT, "arb", "a" * 43),
    ("not-a-room", "verification", "a" * 43)])
def test_malformed_guest_credentials_not_accepted(room, purpose, value):
    with pytest.raises(ValueError):
        guest_digest(KEY, room_id=room, purpose=purpose, value=value)


def test_requires_dedicated_full_length_key():
    with pytest.raises(ValueError):
        guest_digest(b"weak", room_id=EVENT, purpose="verification", value="a" * 43)
