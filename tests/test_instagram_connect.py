import httpx
import pytest

from config.settings import settings
from scripts import instagram_connect as ic


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


@pytest.fixture(autouse=True)
def graph_version(monkeypatch):
    monkeypatch.setattr(settings, "instagram_graph_version", "v26.0")


def test_find_instagram_id_uses_the_page_link_and_bearer_token():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"], seen["auth"] = str(request.url), request.headers["Authorization"]
        return httpx.Response(200, json={"data": [
            {"id": "page1", "instagram_business_account": {"id": "17841", "username": "d_busana_"}},
            {"id": "page2"},
        ]})

    with _client(handler) as client:
        assert ic.find_instagram_id(client, "tok") == "17841"
    assert seen["url"].startswith("https://graph.facebook.com/v26.0/me/accounts")
    assert seen["auth"] == "Bearer tok"


def test_find_instagram_id_refuses_when_ambiguous():
    handler = lambda request: httpx.Response(200, json={"data": []})  # noqa: E731
    with _client(handler) as client, pytest.raises(SystemExit):
        ic.find_instagram_id(client, "tok")
