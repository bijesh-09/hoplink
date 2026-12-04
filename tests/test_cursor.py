import base64
import json
from datetime import UTC, datetime

import pytest

from app.utils.services_helpers import (
    InvalidCursor,
    decode_cursor,
    encode_cursor,
)

SCOPE = {
    "owner_id": 7,
    "created_from": datetime(2026, 11, 1, tzinfo=UTC),
    "created_to": datetime(2026, 11, 30, tzinfo=UTC),
}


def test_cursor_roundtrip():
    ts = datetime(2026, 11, 1, 12, 30, 45, 123456, tzinfo=UTC)
    cursor = encode_cursor(ts, 42, **SCOPE)

    assert "." in cursor
    assert decode_cursor(cursor, **SCOPE) == (ts, 42)


def test_cursor_is_deterministic():
    ts = datetime(2026, 11, 1, tzinfo=UTC)

    assert encode_cursor(ts, 1, **SCOPE) == encode_cursor(ts, 1, **SCOPE)


def test_cursor_scope_is_normalised_to_utc():
    ts = datetime(2026, 11, 1, tzinfo=UTC)
    cursor = encode_cursor(ts, 1, **SCOPE)

    # Same instant, different offset: the cursor still matches.
    offset = datetime.fromisoformat("2026-11-01T05:30:00+05:30")
    assert decode_cursor(
        cursor,
        owner_id=7,
        created_from=offset,
        created_to=SCOPE["created_to"],
    ) == (ts, 1)


def test_cursor_rejects_other_owner():
    cursor = encode_cursor(datetime(2026, 11, 1, tzinfo=UTC), 1, **SCOPE)

    with pytest.raises(InvalidCursor):
        decode_cursor(cursor, **{**SCOPE, "owner_id": 8})


def test_cursor_rejects_changed_window():
    cursor = encode_cursor(datetime(2026, 11, 1, tzinfo=UTC), 1, **SCOPE)

    with pytest.raises(InvalidCursor):
        decode_cursor(cursor, **{**SCOPE, "created_from": None})

    with pytest.raises(InvalidCursor):
        decode_cursor(cursor, **{**SCOPE, "created_to": None})


def test_cursor_rejects_unsigned_payload():
    payload = json.dumps(
        {
            "v": 1,
            "ts": "2026-11-01T00:00:00+00:00",
            "id": 1,
            "o": 7,
            "f": None,
            "t": None,
        },
        separators=(",", ":"),
    ).encode()
    unsigned = base64.urlsafe_b64encode(payload).decode().rstrip("=")

    with pytest.raises(InvalidCursor):
        decode_cursor(unsigned, **SCOPE)


def test_cursor_rejects_tampered_payload():
    cursor = encode_cursor(datetime(2026, 11, 1, tzinfo=UTC), 1, **SCOPE)
    payload, tag = cursor.split(".")
    changed = ("A" if payload[0] != "A" else "B") + payload[1:]

    with pytest.raises(InvalidCursor):
        decode_cursor(f"{changed}.{tag}", **SCOPE)


def test_cursor_rejects_tampered_tag():
    cursor = encode_cursor(datetime(2026, 11, 1, tzinfo=UTC), 1, **SCOPE)
    payload, tag = cursor.split(".")
    changed = ("A" if tag[0] != "A" else "B") + tag[1:]

    with pytest.raises(InvalidCursor):
        decode_cursor(f"{payload}.{changed}", **SCOPE)
