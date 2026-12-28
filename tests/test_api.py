import pytest
from fastapi.testclient import TestClient

from caveau.api import create_app


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(str(tmp_path / "api.db"))) as c:
        yield c


def account(client, owner="ada", currency="EUR"):
    return client.post("/accounts", json={"owner": owner, "currency": currency}).json()["id"]


def post(client, url, key, **body):
    return client.post(url, json=body, headers={"Idempotency-Key": key})


def test_full_flow(client):
    a, b = account(client), account(client, "bruno")
    assert post(client, "/deposits", "deposit-1", account_id=a, amount=500).status_code == 201
    first = post(client, "/transfers", "transfer-1", source_id=a, target_id=b, amount=200)
    again = post(client, "/transfers", "transfer-1", source_id=a, target_id=b, amount=200)
    assert (first.status_code, again.status_code) == (201, 200)
    assert again.headers["Idempotent-Replay"] == "true"
    assert first.json() == again.json()
    assert client.get(f"/accounts/{a}").json()["balance"] == 300
    assert client.get("/audit").json()["ok"] is True


def test_errors_have_a_code(client):
    a, b = account(client), account(client, "bruno")
    broke = post(client, "/transfers", "transfer-1", source_id=a, target_id=b, amount=1)
    assert (broke.status_code, broke.json()["error"]) == (409, "insufficient_funds")
    assert client.get("/accounts/nope").status_code == 404


@pytest.mark.parametrize("amount", [0, -5, 10.5, "10", True, 10**13])
def test_bad_amounts_are_rejected(client, amount):
    assert post(client, "/deposits", "deposit-1", account_id=account(client), amount=amount).status_code == 422


def test_key_is_required(client):
    body = {"account_id": account(client), "amount": 5}
    assert client.post("/deposits", json=body).status_code == 422


def test_entries_are_paged_newest_first(client):
    a = account(client)
    for i in range(1, 6):
        post(client, "/deposits", f"deposit-{i}", account_id=a, amount=i)
    page = client.get(f"/accounts/{a}/entries?limit=2").json()
    rest = client.get(f"/accounts/{a}/entries?limit=10&before={page['next_before']}").json()
    assert [e["amount"] for e in page["entries"]] == [5, 4]
    assert [e["amount"] for e in rest["entries"]] == [3, 2, 1]
    assert rest["next_before"] is None
