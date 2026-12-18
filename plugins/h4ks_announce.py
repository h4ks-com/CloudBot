"""h4ks portal integration: announcements and registration link.

Commands:
  .announce <message>  — post an announcement to h4ks.com (botcontrol only)
  .register            — reply with the h4ks.com registration link

Config (in config.json under "h4ks"):
  {
    "h4ks": {
      "announce_api_url": "https://h4ks.com/api/announce/",
      "announce_api_token": "your-raw-token-here"
    }
  }

Token setup on the Django side:
  1. Create an ApiToken in Django admin — the raw token is shown once on creation.
  2. Put the raw token in config.json under announce_api_token.
"""

import asyncio
from typing import Annotated, Any

import aiohttp

from cloudbot import hook
from cloudbot.bot import CloudBot
from cloudbot.hook import Arg

_TIMEOUT = aiohttp.ClientTimeout(total=8.0)


def _cfg(bot: CloudBot) -> dict[str, Any]:
    return bot.config.get("h4ks", {})


@hook.command("announce", permissions=["botcontrol"])
async def announce_cmd(
    nick: str,
    bot: CloudBot,
    message: Annotated[str, Arg("Announcement text")],
) -> str:
    """post an announcement to the h4ks.com portal"""
    cfg = _cfg(bot)
    api_url: str | None = cfg.get("announce_api_url")
    api_token: str | None = cfg.get("announce_api_token")

    if not api_url or not api_token:
        return "announce: not configured (missing h4ks.announce_api_url or announce_api_token)"

    payload = {"body": message, "author": nick, "source": "bot"}
    headers = {
        "Authorization": f"Bearer {api_token}",
        "Content-Type": "application/json",
    }

    try:
        async with aiohttp.ClientSession(timeout=_TIMEOUT) as session:
            async with session.post(
                api_url, json=payload, headers=headers
            ) as resp:
                if resp.status == 201:
                    data = await resp.json()
                    return f"announced (id:{data.get('id')}) — {message[:60]}"
                body = await resp.text()
                return f"announce failed: HTTP {resp.status} — {body[:80]}"
    except (aiohttp.ClientError, asyncio.TimeoutError, ConnectionError) as e:
        return f"announce error: {e}"


@hook.command("register", autohelp=False)
def register_cmd(bot: CloudBot) -> str:
    """- get the link to create an h4ks.com account"""
    base_url: str = _cfg(bot).get("base_url", "https://h4ks.com")
    return f"You can register here: {base_url}/sign-up/"
