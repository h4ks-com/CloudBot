import json

import pytest
import requests

from cloudbot.util.mcp import parse_mcp_body

URL = "https://example.com/mcp"
MESSAGE = {"result": {"tools": [{"description": "takes data: URLs, größe"}]}}
BODY = json.dumps(MESSAGE, ensure_ascii=False)
NOTIFICATION = 'data: {"method":"notifications/message"}'


@pytest.mark.parametrize(
    ("content_type", "body", "expected"),
    [
        ("application/json", BODY, MESSAGE),
        ("text/event-stream", f"event: message\ndata: {BODY}\n\n", MESSAGE),
        ("text/event-stream", f"{NOTIFICATION}\n\ndata: {BODY}\n\n", MESSAGE),
        (
            "text/event-stream",
            'data: {"error":{"message":"missing q"},"id":1}\n\n',
            {"error": {"message": "missing q"}},
        ),
        ("text/event-stream", "event: ping\n\n", {}),
    ],
)
def test_parse_mcp_body(mock_requests, content_type, body, expected):
    mock_requests.add(
        "POST", URL, body=body.encode(), content_type=content_type
    )
    assert parse_mcp_body(requests.post(URL, timeout=1)) == expected


def test_a_line_separator_inside_a_string_is_read(mock_requests):
    mock_requests.add(
        "POST",
        URL,
        body='data: {"result":"a\u2028b"}\n\n'.encode(),
        content_type="text/event-stream",
    )
    assert parse_mcp_body(requests.post(URL, timeout=1)) == {"result": "a\nb"}
