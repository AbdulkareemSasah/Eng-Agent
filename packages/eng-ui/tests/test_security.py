from collections.abc import MutableMapping
from typing import Any

import pytest

from eng_ui.security import COOKIE, LaunchTokenMiddleware

pytestmark = pytest.mark.anyio
TOKEN = "-".join(("launch", "test", "value"))  # built at run time: a test value, not a secret


async def _inner(scope: MutableMapping[str, Any], receive: Any, send: Any) -> None:
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


async def _call(host: str, *, query: str = "", cookie: str = "", kind: str = "http") -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []
    headers = [(b"host", host.encode())] + ([(b"cookie", cookie.encode())] if cookie else [])
    scope = {"type": kind, "path": "/runs/x", "query_string": query.encode(), "headers": headers}

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(dict(message))

    async def receive() -> MutableMapping[str, Any]:
        return {}

    await LaunchTokenMiddleware(_inner, TOKEN)(scope, receive, send)
    return sent


async def test_launch_token_becomes_a_session_cookie() -> None:
    start = (await _call("127.0.0.1:8080", query=f"launch={TOKEN}"))[0]
    assert start["status"] == 303
    headers = dict(start["headers"])
    assert headers[b"location"] == b"/runs/x"
    assert f"{COOKIE}={TOKEN}".encode() in headers[b"set-cookie"]


async def test_cookie_lets_the_request_through() -> None:
    assert (await _call("localhost:1", cookie=f"a=b; {COOKIE}={TOKEN}"))[0]["status"] == 200


@pytest.mark.parametrize(
    ("host", "query", "cookie"),
    [
        ("127.0.0.1:1", "", ""),
        ("127.0.0.1:1", "launch=wrong", ""),
        ("127.0.0.1:1", "", f"{COOKIE}=wrong"),
        ("evil.example:1", f"launch={TOKEN}", f"{COOKIE}={TOKEN}"),
    ],
)
async def test_everything_else_is_refused(host: str, query: str, cookie: str) -> None:
    assert (await _call(host, query=query, cookie=cookie))[0]["status"] == 403


async def test_websocket_without_cookie_is_closed() -> None:
    assert (await _call("127.0.0.1:1", kind="websocket"))[0] == {"type": "websocket.close", "code": 1008}
