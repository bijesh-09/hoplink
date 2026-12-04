import pytest
from fastapi import status
from httpx import AsyncClient

REGISTER = "/api/v1/auth/register"
LOGIN = "/api/v1/auth/login"


async def test_register_then_login(client: AsyncClient):
    res = await client.post(
        REGISTER, json={"username": "Alice", "password": "password123"}
    )
    assert res.status_code == status.HTTP_201_CREATED, res.text

    body = res.json()
    assert body["username"] == "alice"
    assert body["role"] == "user"
    assert "password" not in body
    assert "password_hash" not in body

    res = await client.post(
        LOGIN, data={"username": "alice", "password": "password123"}
    )
    assert res.status_code == status.HTTP_200_OK, res.text
    assert res.json()["token_type"] == "bearer"
    assert res.json()["access_token"]


async def test_login_is_case_insensitive(client: AsyncClient):
    await client.post(
        REGISTER, json={"username": "Alice", "password": "password123"}
    )

    res = await client.post(
        LOGIN, data={"username": "alice", "password": "password123"}
    )
    assert res.status_code == status.HTTP_200_OK, res.text


async def test_duplicate_username_returns_409(client: AsyncClient):
    payload = {"username": "alice", "password": "password123"}
    assert (
        await client.post(REGISTER, json=payload)
    ).status_code == status.HTTP_201_CREATED

    res = await client.post(REGISTER, json=payload)
    assert res.status_code == status.HTTP_409_CONFLICT
    assert res.json()["detail"] == "Username is already taken!"


@pytest.mark.parametrize(
    "password",
    ["short", "x" * 129, ""],
    ids=["too-short", "too-long", "empty"],
)
async def test_register_rejects_bad_password(
    client: AsyncClient, password: str
):
    res = await client.post(
        REGISTER, json={"username": "alice", "password": password}
    )
    assert res.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


async def test_register_rejects_whitespace_in_username(client: AsyncClient):
    res = await client.post(
        REGISTER, json={"username": "al ice", "password": "password123"}
    )
    assert res.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


async def test_login_wrong_password_returns_401(client: AsyncClient):
    await client.post(
        REGISTER, json={"username": "alice", "password": "password123"}
    )

    res = await client.post(
        LOGIN, data={"username": "alice", "password": "wrong-password"}
    )
    assert res.status_code == status.HTTP_401_UNAUTHORIZED
    assert res.json()["detail"] == "Incorrect password"


async def test_login_unknown_user_returns_404(client: AsyncClient):
    res = await client.post(
        LOGIN, data={"username": "nobody", "password": "password123"}
    )
    assert res.status_code == status.HTTP_404_NOT_FOUND
    assert "not found" in res.json()["detail"]


async def test_protected_endpoint_without_token_returns_401(
    client: AsyncClient,
):
    res = await client.get("/api/v1/links")
    assert res.status_code == status.HTTP_401_UNAUTHORIZED


async def test_protected_endpoint_with_bad_token_returns_401(
    client: AsyncClient,
):
    res = await client.get(
        "/api/v1/links",
        headers={"Authorization": "Bearer not-a-real-token"},
    )
    assert res.status_code == status.HTTP_401_UNAUTHORIZED
