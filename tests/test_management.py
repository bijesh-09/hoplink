from datetime import UTC, datetime

import pytest
from fastapi import status
from httpx import AsyncClient
from sqlalchemy import select, text

from app.models import Link

BASE = "/api/v1/links"


async def create_link(
    client: AsyncClient, headers: dict | None = None, **body
):
    res = await client.post(
        BASE,
        json={"url": "https://example.com/x", **body},
        headers=headers or {},
    )
    assert res.status_code == status.HTTP_201_CREATED, res.text
    return res


async def test_create_with_auth_sets_owner_and_location(
    client: AsyncClient, make_user
):
    headers = await make_user()

    res = await create_link(client, headers=headers)
    code = res.json()["code"]
    assert res.headers["Location"] == f"/api/v1/links/{code}"
    assert res.json()["status"] == "active"

    listing = await client.get(BASE, headers=headers)
    assert [item["code"] for item in listing.json()["items"]] == [code]


async def test_anonymous_link_is_not_in_my_list(
    client: AsyncClient, make_user
):
    await create_link(client)  # no auth -> owner_id NULL
    headers = await make_user()

    listing = await client.get(BASE, headers=headers)
    assert listing.json()["items"] == []


async def test_create_rejects_extra_fields(client: AsyncClient):
    res = await client.post(
        BASE,
        json={"url": "https://example.com/x", "status": "active"},
    )
    assert res.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


async def test_create_rejects_url_over_2048_chars(client: AsyncClient):
    res = await client.post(
        BASE, json={"url": "https://example.com/" + "a" * 2048}
    )
    assert res.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


@pytest.mark.parametrize(
    "limit",
    [0, 101],
    ids=["below-min", "above-max"],
)
async def test_list_rejects_out_of_range_limit(
    client: AsyncClient, make_user, limit: int
):
    headers = await make_user()

    res = await client.get(BASE, headers=headers, params={"limit": limit})
    assert res.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


async def test_list_is_scoped_to_the_owner(
    client: AsyncClient, make_user
):
    alice_headers = await make_user("alice")
    bob_headers = await make_user("bob")

    await create_link(client, headers=alice_headers)
    await create_link(client, headers=alice_headers)
    await create_link(client, headers=bob_headers)

    alice_codes = {
        i["code"]
        for i in (await client.get(BASE, headers=alice_headers)).json()["items"]
    }
    bob_codes = {
        i["code"]
        for i in (await client.get(BASE, headers=bob_headers)).json()["items"]
    }

    assert len(alice_codes) == 2
    assert len(bob_codes) == 1
    assert alice_codes.isdisjoint(bob_codes)


async def test_list_is_newest_first_and_walks_every_page(
    client: AsyncClient, make_user
):
    headers = await make_user()
    created = [
        (await create_link(client, headers=headers)).json()["code"]
        for _ in range(5)
    ]

    seen: list[str] = []
    cursor: str | None = None
    pages = 0

    while True:
        params = {"limit": 2}
        if cursor is not None:
            params["cursor"] = cursor

        res = await client.get(BASE, headers=headers, params=params)
        assert res.status_code == status.HTTP_200_OK, res.text

        body = res.json()
        seen.extend(item["code"] for item in body["items"])
        pages += 1
        cursor = body["next_cursor"]
        if cursor is None:
            break
        assert pages < 10, "pagination never ended"

    assert pages == 3
    assert seen == list(reversed(created))


async def test_list_allows_changing_limit_mid_walk(
    client: AsyncClient, make_user
):
    """limit is not in the cursor, so page size can change between pages."""
    headers = await make_user()
    created = [
        (await create_link(client, headers=headers)).json()["code"]
        for _ in range(5)
    ]

    first = await client.get(BASE, headers=headers, params={"limit": 2})
    assert first.status_code == status.HTTP_200_OK
    seen = [item["code"] for item in first.json()["items"]]

    cursor = first.json()["next_cursor"]
    assert cursor is not None

    second = await client.get(
        BASE,
        headers=headers,
        params={"limit": 3, "cursor": cursor},
    )
    assert second.status_code == status.HTTP_200_OK, second.text
    seen.extend(item["code"] for item in second.json()["items"])

    assert seen == list(reversed(created))
    assert second.json()["next_cursor"] is None


async def test_list_invalid_cursor_returns_422(
    client: AsyncClient, make_user
):
    headers = await make_user()

    res = await client.get(
        BASE, headers=headers, params={"cursor": "not-a-cursor"}
    )
    assert res.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert "cursor" in res.json()["detail"]


async def test_list_tampered_cursor_returns_422(
    client: AsyncClient, make_user
):
    headers = await make_user()
    for _ in range(3):
        await create_link(client, headers=headers)

    first = await client.get(BASE, headers=headers, params={"limit": 1})
    cursor = first.json()["next_cursor"]
    assert cursor is not None

    payload, tag = cursor.split(".", 1)
    changed = ("A" if payload[0] != "A" else "B") + payload[1:]

    res = await client.get(
        BASE,
        headers=headers,
        params={"limit": 1, "cursor": f"{changed}.{tag}"},
    )
    assert res.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


async def test_cursor_dropped_when_window_changes(
    client: AsyncClient, make_user
):
    headers = await make_user()
    for _ in range(3):
        await create_link(client, headers=headers)

    first = await client.get(BASE, headers=headers, params={"limit": 1})
    cursor = first.json()["next_cursor"]
    assert cursor is not None

    # The cursor was signed with f=None/t=None; adding a window invalidates it.
    res = await client.get(
        BASE,
        headers=headers,
        params={
            "limit": 1,
            "cursor": cursor,
            "created_from": "2020-01-01T00:00:00Z",
        },
    )
    assert res.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


async def test_cursor_dropped_for_another_user(
    client: AsyncClient, make_user
):
    alice_headers = await make_user("alice")
    bob_headers = await make_user("bob")

    for _ in range(3):
        await create_link(client, headers=alice_headers)

    first = await client.get(BASE, headers=alice_headers, params={"limit": 1})
    cursor = first.json()["next_cursor"]
    assert cursor is not None

    # The cursor carries owner_id=alice, so bob cannot reuse it.
    res = await client.get(
        BASE, headers=bob_headers, params={"limit": 1, "cursor": cursor}
    )
    assert res.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


async def test_get_own_link(client: AsyncClient, make_user):
    headers = await make_user()
    code = (await create_link(client, headers=headers)).json()["code"]

    res = await client.get(f"{BASE}/{code}", headers=headers)
    assert res.status_code == status.HTTP_200_OK
    assert res.json()["code"] == code
    assert res.json()["status"] == "active"


async def test_get_missing_link_returns_404(
    client: AsyncClient, make_user
):
    headers = await make_user()

    res = await client.get(f"{BASE}/doesnotexist", headers=headers)
    assert res.status_code == status.HTTP_404_NOT_FOUND
    assert res.json()["detail"] == "Link not found"


async def test_get_someone_elses_link_returns_403(
    client: AsyncClient, make_user
):
    alice_headers = await make_user("alice")
    bob_headers = await make_user("bob")
    code = (await create_link(client, headers=alice_headers)).json()["code"]

    res = await client.get(f"{BASE}/{code}", headers=bob_headers)
    assert res.status_code == status.HTTP_403_FORBIDDEN
    assert res.json()["detail"] == "You do not own this link"


async def test_patch_changes_target_expiry_and_status(
    client: AsyncClient, make_user
):
    headers = await make_user()
    code = (await create_link(client, headers=headers)).json()["code"]

    # one field only -> catches the old KeyError (500)
    res = await client.patch(
        f"{BASE}/{code}",
        headers=headers,
        json={"url": "https://example.com/new-target"},
    )
    assert res.status_code == status.HTTP_200_OK, res.text
    assert res.json()["target_url"] == "https://example.com/new-target"

    redirect = await client.get(f"/{code}", follow_redirects=False)
    assert redirect.headers["Location"] == "https://example.com/new-target"

    # expiry set (one field)
    res = await client.patch(
        f"{BASE}/{code}",
        headers=headers,
        json={"expires_at": "2027-06-01T00:00:00Z"},
    )
    assert res.status_code == status.HTTP_200_OK, res.text
    assert res.json()["expires_at"].startswith("2027-06-01")

    # expiry clear (explicit null, not omitted)
    res = await client.patch(
        f"{BASE}/{code}", headers=headers, json={"expires_at": None}
    )
    assert res.status_code == status.HTTP_200_OK, res.text
    assert res.json()["expires_at"] is None

    # disable -> 410
    res = await client.patch(
        f"{BASE}/{code}", headers=headers, json={"status": "disabled"}
    )
    assert res.status_code == status.HTTP_200_OK, res.text
    assert res.json()["status"] == "disabled"
    assert (
        await client.get(f"/{code}", follow_redirects=False)
    ).status_code == status.HTTP_410_GONE

    # re-enable -> 302
    res = await client.patch(
        f"{BASE}/{code}", headers=headers, json={"status": "active"}
    )
    assert res.status_code == status.HTTP_200_OK, res.text
    assert res.json()["status"] == "active"
    assert (
        await client.get(f"/{code}", follow_redirects=False)
    ).status_code == status.HTTP_302_FOUND


async def test_patch_empty_body_returns_422(
    client: AsyncClient, make_user
):
    headers = await make_user()
    code = (await create_link(client, headers=headers)).json()["code"]

    res = await client.patch(f"{BASE}/{code}", headers=headers, json={})
    assert res.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


async def test_patch_rejects_null_url_and_status(
    client: AsyncClient, make_user
):
    headers = await make_user()
    code = (await create_link(client, headers=headers)).json()["code"]

    for body in ({"url": None}, {"status": None}):
        res = await client.patch(f"{BASE}/{code}", headers=headers, json=body)
        assert res.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


async def test_patch_rejects_extra_fields(
    client: AsyncClient, make_user
):
    headers = await make_user()
    code = (await create_link(client, headers=headers)).json()["code"]

    res = await client.patch(
        f"{BASE}/{code}",
        headers=headers,
        json={"status": "disabled", "custom_alias": "nope"},
    )
    assert res.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


async def test_patch_rejects_past_expiry(
    client: AsyncClient, make_user
):
    headers = await make_user()
    code = (await create_link(client, headers=headers)).json()["code"]

    res = await client.patch(
        f"{BASE}/{code}",
        headers=headers,
        json={"expires_at": "2020-01-01T00:00:00Z"},
    )
    assert res.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


async def test_patch_someone_elses_link_returns_403(
    client: AsyncClient, make_user
):
    alice_headers = await make_user("alice")
    bob_headers = await make_user("bob")
    code = (await create_link(client, headers=alice_headers)).json()["code"]

    res = await client.patch(
        f"{BASE}/{code}", headers=bob_headers, json={"status": "disabled"}
    )
    assert res.status_code == status.HTTP_403_FORBIDDEN


async def test_delete_is_soft_and_hides_the_link(
    client: AsyncClient, make_user, session_factory
):
    headers = await make_user()
    code = (await create_link(client, headers=headers)).json()["code"]

    res = await client.delete(f"{BASE}/{code}", headers=headers)
    assert res.status_code == status.HTTP_204_NO_CONTENT
    assert res.content == b""

    assert (
        await client.get(f"{BASE}/{code}", headers=headers)
    ).status_code == status.HTTP_404_NOT_FOUND
    assert (
        await client.get(f"/{code}", follow_redirects=False)
    ).status_code == status.HTTP_404_NOT_FOUND
    assert (await client.get(BASE, headers=headers)).json()["items"] == []

    # row still exists, tombstoned
    async with session_factory() as session:
        link = await session.scalar(
            select(Link).where(Link.code == code)
        )

    assert link is not None
    assert link.deleted_at is not None
    assert link.status == "disabled"


async def test_delete_twice_returns_404(
    client: AsyncClient, make_user
):
    headers = await make_user()
    code = (await create_link(client, headers=headers)).json()["code"]

    assert (
        await client.delete(f"{BASE}/{code}", headers=headers)
    ).status_code == status.HTTP_204_NO_CONTENT
    assert (
        await client.delete(f"{BASE}/{code}", headers=headers)
    ).status_code == status.HTTP_404_NOT_FOUND


async def test_delete_someone_elses_link_returns_403(
    client: AsyncClient, make_user
):
    alice = await make_user("alice")
    bob = await make_user("bob")
    code = (await create_link(client, headers=alice)).json()["code"]

    res = await client.delete(f"{BASE}/{code}", headers=bob)
    assert res.status_code == status.HTTP_403_FORBIDDEN


async def test_list_filters_by_created_range(
    client: AsyncClient, make_user, session_factory
):
    headers = await make_user()
    codes = [
        (await create_link(client, headers=headers)).json()["code"]
        for _ in range(3)
    ]
    dates = [
        datetime(2026, 11, 1, tzinfo=UTC),
        datetime(2026, 11, 2, tzinfo=UTC),
        datetime(2026, 11, 3, tzinfo=UTC),
    ]

    async with session_factory() as session:
        for code, created_at in zip(codes, dates):
            await session.execute(
                text(
                    "UPDATE links SET created_at = :created_at "
                    "WHERE code = :code"
                ),
                {"created_at": created_at, "code": code},
            )
        await session.commit()

    res = await client.get(
        BASE,
        headers=headers,
        params={
            "created_from": "2026-11-02T00:00:00Z",
            "created_to": "2026-11-04T00:00:00Z",
        },
    )
    assert res.status_code == status.HTTP_200_OK, res.text

    # DESC: Nov 3 then Nov 2 (Nov 1 is below the lower bound)
    assert [i["code"] for i in res.json()["items"]] == [codes[2], codes[1]]


async def test_list_rejects_naive_bound(
    client: AsyncClient, make_user
):
    headers = await make_user()

    res = await client.get(
        BASE, headers=headers, params={"created_from": "2026-11-01"}
    )
    assert res.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


async def test_list_inverted_range_returns_422(
    client: AsyncClient, make_user
):
    headers = await make_user()

    res = await client.get(
        BASE,
        headers=headers,
        params={
            "created_from": "2026-11-04T00:00:00Z",
            "created_to": "2026-11-02T00:00:00Z",
        },
    )
    assert res.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    # Pydantic query-model errors come back as a list of details.
    assert "created_from" in res.text
