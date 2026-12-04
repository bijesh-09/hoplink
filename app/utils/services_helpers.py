import base64
import binascii
import hashlib
import hmac
import json
from datetime import UTC, datetime
from urllib.parse import urlsplit

from app.config import settings


class InvalidCursor(Exception):
    pass


def _host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


_CURSOR_VERSION = 1
_CURSOR_KEY = settings.CURSOR_KEY.encode()  # raw bytes of the CURSOR_KEY


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")
    # encodes the raw bytes to base64 format making it url safe where '+' and '/' are replaced by '-', '_' resp to make url parsing unbroken
    # decode() is further used to convert raw b'XYFDS...' to normal str to be sent over json
    # rstrip("=") is used to strip off the padded '=' used by base64 make chars multiple of 4


def _b64d(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


# we are applying the same mechanism that jwt uses to encode or decode token.
# create a signature hash by hashing the combined bytes of the key and payload
# reason continued in encode_cursor()
def _cursor_tag(payload: bytes) -> bytes:
    prefix = f"cursor:v{_CURSOR_VERSION}:".encode()  # convert the prefix to bytes
    return hmac.new(
        _CURSOR_KEY, prefix + payload, hashlib.sha256
    ).digest()


def _window_value(value: datetime | None) -> str | None:
    # Normalise to UTC so the same instant compares equal even when the client
    # expresses it with a different offset ("Z", "+00:00", "+05:30", ...).
    if value is None:
        return None
    if value.tzinfo is None:
        raise ValueError("cursor datetime must include a timezone")
    return value.astimezone(UTC).isoformat()


def encode_cursor(
    created_at: datetime,
    link_id: int,
    *,
    owner_id: int,
    created_from: datetime | None,
    created_to: datetime | None,
) -> str:
    # json.dumps() serializes our dict obj to a JSON formatted str and encode turns that str to raw bytes
    # .isoformat() converts the python datetime obj into plain ISO8601 format str so that json can serialize it
    payload = json.dumps(
        {
            "v": _CURSOR_VERSION,
            "ts": _window_value(created_at),
            "id": link_id,
            # Bind the cursor to the exact query it came from. If the owner or
            # the time window changes, decode_cursor() rejects it.
            "o": owner_id,
            "f": _window_value(created_from),
            "t": _window_value(created_to),
        },
        separators=(",", ":"),  # Strips off spaces left after ",", ":". Saves 1 byte per key-value pair and item, keeping cursor slightly shorter.
    ).encode()

    # once we get the signature hash, we return the encoded cursor as encoded combination of the payload and the signature hash
    return f"{_b64e(payload)}.{_b64e(_cursor_tag(payload))}"


def decode_cursor(
    cursor: str,
    *,
    owner_id: int,
    created_from: datetime | None,
    created_to: datetime | None,
) -> tuple[datetime, int]:
    try:
        payload_b64, tag_b64 = cursor.split(".", 1)  # here 1 means at most only one split can be done i.e there will only be 2 parts
        payload = _b64d(payload_b64)
        tag = _b64d(tag_b64)

        # compare if the received tag hash, and the hash generated from the received payload are same or not
        if not hmac.compare_digest(tag, _cursor_tag(payload)):
            raise InvalidCursor("bad cursor signature")

        # convert the JSON formatted str into python dict
        data = json.loads(payload)
        if not isinstance(data, dict):
            raise InvalidCursor("malformed cursor payload")
        if data.get("v") != _CURSOR_VERSION:
            raise InvalidCursor("unsupported cursor version")

        # The cursor is only valid for the same owner and the same time
        # window. Any filter change drops it and the client starts at page 1.
        if data.get("o") != owner_id:
            raise InvalidCursor("cursor does not belong to this user")
        if (
            data.get("f") != _window_value(created_from)
            or data.get("t") != _window_value(created_to)
        ):
            raise InvalidCursor("cursor does not match this time window")

        created_at = datetime.fromisoformat(data["ts"])
        if created_at.tzinfo is None:
            raise InvalidCursor("cursor datetime must include a timezone")

        return created_at, int(data["id"])
    except InvalidCursor:
        raise
    except (ValueError, TypeError, KeyError, binascii.Error) as exc:
        raise InvalidCursor from exc
