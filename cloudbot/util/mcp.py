"""Reading the JSON-RPC body of an MCP response."""

import json
from collections.abc import Iterator
from typing import TypedDict

import requests

_SSE_FIELDS = ("data:", "event:", "id:", "retry:")


class JsonRpcMessage(TypedDict, total=False):
    result: object
    error: object


def _sse_payloads(text: str) -> Iterator[dict]:
    """Every JSON-RPC payload in an SSE body, in order.

    Servers embed literal newlines inside JSON string values, so one SSE
    'data:' event spans many physical lines. We collect continuation lines
    and join with the JSON newline escape so json.loads can parse.
    """
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        if not lines[i].startswith("data:"):
            i += 1
            continue
        chunk_parts = [lines[i][5:]]
        j = i + 1
        while j < len(lines):
            ln = lines[j]
            if not ln or any(ln.startswith(f) for f in _SSE_FIELDS):
                break
            chunk_parts.append(ln)
            j += 1
        chunk = "\\n".join(chunk_parts).strip()
        i = j
        if not chunk or chunk == "[DONE]":
            continue
        try:
            parsed = json.loads(chunk)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            yield parsed


def parse_mcp_body(response: requests.Response) -> JsonRpcMessage:
    """The JSON-RPC answer in a response, sent as plain JSON or as SSE.

    Empty when the body carries neither a result nor an error.
    """
    # Servers send SSE with no charset, which requests decodes as ISO-8859-1.
    response.encoding = "utf-8"
    # A JSON body can contain "data:" too, so only the header tells them apart.
    if "text/event-stream" in response.headers.get("content-type", ""):
        payloads = _sse_payloads(response.text)
    else:
        payloads = iter([response.json()])
    for payload in payloads:
        if not isinstance(payload, dict):
            continue
        if payload.get("error") is not None:
            return {"error": payload["error"]}
        if "result" in payload:
            return {"result": payload["result"]}
    return {}
