"""Transport for MCP servers reached over Streamable HTTP.

Servers are declared in config under `plugins.agent.mcp_servers` and their tools
are read off the wire, so a server that grows a tool needs no change here.
"""

import json
import logging
from dataclasses import dataclass

import requests

from cloudbot.util.mcp import parse_mcp_body

logger = logging.getLogger("cloudbot")

_PROTOCOL_VERSION = "2024-11-05"


def extract_mcp_content(result: dict) -> str:
    """Extract meaningful text from an MCP tool result.

    Prefers resource.text; falls back to text items. If isError=true the
    output is wrapped in '(error: …)' so the agent and tracker treat it
    as a failure (otherwise the model retries 'branch already exists' loops).
    """
    is_err = bool(result.get("isError"))
    content = result.get("content", [])
    if not isinstance(content, list):
        body = json.dumps(result)[:8000]
    else:
        resource_parts = [
            c["resource"]["text"]
            for c in content
            if c.get("type") == "resource"
            and isinstance(c.get("resource"), dict)
            and "text" in c["resource"]
        ]
        if resource_parts:
            body = "\n".join(resource_parts)
        else:
            text_parts = [
                c.get("text", "") for c in content if c.get("type") == "text"
            ]
            body = (
                "\n".join(text_parts)
                if text_parts
                else json.dumps(result)[:8000]
            )
    return f"(error: {body})" if is_err else body


@dataclass(frozen=True)
class MCPServer:
    name: str
    url: str
    headers: dict[str, str]
    timeout_s: int


def read_result(response: requests.Response) -> dict | str:
    """The JSON-RPC result dict from a response body, or an '(error …)' string."""
    message = parse_mcp_body(response)
    if not message:
        return "(no result in the MCP response)"
    if "error" in message:
        err = message["error"]
        msg = err.get("message") if isinstance(err, dict) else None
        return f"(mcp error: {msg or err})"
    result = message.get("result")
    return result if isinstance(result, dict) else {}


def _handshake(server: MCPServer) -> tuple[dict | str, dict[str, str]]:
    """Open a session and return what the server said about itself.

    Stateful servers hand out a session id here and reject later calls without
    it; stateless ones ignore it, so carrying it always is safe.
    """
    headers = {
        **server.headers,
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    response = requests.post(
        server.url,
        json={
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {
                "protocolVersion": _PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "cloudbot-agent", "version": "1.0"},
            },
        },
        headers=headers,
        timeout=10,
    )
    response.raise_for_status()
    session_id = response.headers.get("mcp-session-id", "")
    if session_id:
        headers["mcp-session-id"] = session_id
    return read_result(response), headers


def rpc(server: MCPServer, method: str, params: dict) -> dict | str:
    """One JSON-RPC call, returning the result dict or an '(error …)' string."""
    try:
        _, headers = _handshake(server)
        response = requests.post(
            server.url,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": method,
                "params": params,
            },
            headers=headers,
            timeout=server.timeout_s,
        )
        response.raise_for_status()
        return read_result(response)
    except requests.RequestException as e:
        logger.warning("mcp %s %s request failed: %s", server.name, method, e)
        return f"(error calling {server.name}: {e})"
    except ValueError as e:
        logger.exception("mcp %s %s parsing failed", server.name, method)
        return f"(error parsing {server.name} response: {type(e).__name__})"


def server_manifest(server: MCPServer) -> tuple[str, list[dict]]:
    """Ask a server what it is and what it can do.

    Returns its instructions (empty when it offers none) and its tools. A server
    that is down yields no tools, so the agent simply runs without them.
    """
    try:
        init, headers = _handshake(server)
        response = requests.post(
            server.url,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/list",
                "params": {},
            },
            headers=headers,
            timeout=server.timeout_s,
        )
        response.raise_for_status()
        listed = read_result(response)
    except requests.RequestException as e:
        logger.warning("mcp %s discovery failed: %s", server.name, e)
        return "", []
    except ValueError:
        logger.exception("mcp %s discovery parsing failed", server.name)
        return "", []

    instructions = ""
    if isinstance(init, dict):
        instructions = str(init.get("instructions") or "").strip()
    if isinstance(listed, str):
        logger.warning("mcp %s tools/list failed: %s", server.name, listed)
        return instructions, []
    tools = listed.get("tools")
    if not isinstance(tools, list):
        return instructions, []
    return instructions, [t for t in tools if isinstance(t, dict)]


def call_tool(server: MCPServer, tool_name: str, args: dict) -> str:
    """Invoke a remote tool and return its text content."""
    raw = rpc(server, "tools/call", {"name": tool_name, "arguments": args})
    if isinstance(raw, str):
        return raw
    return extract_mcp_content(raw)
