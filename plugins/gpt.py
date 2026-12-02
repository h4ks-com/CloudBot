import copy
import importlib
import re
import time
from collections import deque
from typing import Annotated
from urllib.parse import urlparse

import jwt
import pywikibot
import requests
from markitdown import MarkItDown
from pywikibot import input as original_pywikibot_input

from cloudbot import hook
from cloudbot.agent import backends, resolve_config_path
from cloudbot.bot import CloudBot, bot
from cloudbot.clients.irc import IrcClient
from cloudbot.event import CommandEvent
from cloudbot.hook import Arg
from cloudbot.util import formatting
from cloudbot.util.ai_common import (
    APP_HTML_PROMPT_SUFFIX,
    Message,
    RoleType,
    clear_history,
    copy_history,
    detect_code_blocks,
    format_reply_lines,
    get_or_create_history,
    truncate_or_paste,
    upload_history,
    upload_html_app,
)
from cloudbot.util.web import get_session
from plugins.huggingface import (
    ALIASES,
    HuggingFaceClient,
    attempt_inference,
    process_response,
)
from plugins.wikis import WIKI_APIS, search

from .youtube import get_client, get_video_info, youtube_re

API_URL = "https://g4f.h4ks.com/api/completions"
MAX_SUMMARIZE_MESSAGES = 1000
AGI_HISTORY_LENGTH = 50
MAX_USER_HISTORY_LENGTH = 32

WIKI = ("wikih4ks", "wh")


def patch_input(wiki_password: str):
    def mock_input(question, password=False, default="", force=False):
        if password:
            return wiki_password
        return original_pywikibot_input(
            question, password=password, default=default, force=force
        )

    pywikibot.input = mock_input


@hook.on_start()
def on_start():
    wiki_password = bot.config.get_api_key("wiki_password")
    if not wiki_password:
        return
    patch_input(wiki_password)


def generate_z_ai_token(apikey: str, exp_seconds: int = 3600) -> str:
    try:
        api_id, secret = apikey.split(".")
    except ValueError as e:
        raise ValueError(f"Invalid Z.ai API key format: {e}") from e

    payload = {
        "api_key": api_id,
        "exp": int(round(time.time() * 1000)) + exp_seconds * 1000,
        "timestamp": int(round(time.time() * 1000)),
    }

    return jwt.encode(
        payload,
        secret,
        algorithm="HS256",
        headers={"alg": "HS256", "sign_type": "SIGN"},
    )


def get_completion(messages: list[Message]) -> str:
    z_ai_key = bot.config.get_api_key("z_ai")

    if z_ai_key:
        z_ai_endpoint = bot.config.get(
            "z_ai_endpoint", "https://api.z.ai/api/paas/v4/chat/completions"
        )
        z_ai_model = bot.config.get("z_ai_model", "glm-5.1")

        token = generate_z_ai_token(z_ai_key)

        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }

        json_data = {
            "model": z_ai_model,
            "messages": [message.as_dict() for message in messages],
        }

        response = get_session().post(
            z_ai_endpoint, headers=headers, json=json_data
        )
        response.raise_for_status()
        return response.json()["choices"][0]["message"]["content"]
    else:
        headers = {
            "accept": "application/json",
            "Content-Type": "application/json",
        }

        json_data = {
            "messages": [message.as_dict() for message in messages],
        }

        response = get_session().post(API_URL, headers=headers, json=json_data)
        response.raise_for_status()
        return response.json()["completion"]


gpt_messages_cache: dict[tuple[str, str], deque[Message]] = {}


@hook.command("gpt")
def gpt_command(
    nick: str, chan: str, text: Annotated[str, Arg("Prompt for the LLM")]
) -> str | list[str]:
    """Get a response from text generating LLM."""

    history = get_or_create_history(
        gpt_messages_cache, chan, nick, MAX_USER_HISTORY_LENGTH
    )
    history.append(Message(role="user", content=text))
    try:
        response = get_completion(list(history))
    except requests.HTTPError as e:
        return f"Error: {e}"
    history.append(Message(role="assistant", content=response))
    return truncate_or_paste(
        response,
        nick,
        list(history),
        f"{nick}'s GPT conversation in {chan}",
    )


def create_web_app(text: str, history: list[Message] | deque[Message]) -> str:
    history.append(Message(role="user", content=text + APP_HTML_PROMPT_SUFFIX))
    try:
        response = get_completion(list(history))
    except requests.HTTPError as e:
        return f"Error: {e}"

    history.append(Message(role="assistant", content=response))
    code_blocks = detect_code_blocks(response)
    if not code_blocks:
        return "No code block found in the response. Try .gptclear or see what happened with .gptpaste."

    return upload_html_app(code_blocks[0])


@hook.command("gptweb", "gptapp")
def gpt_app(
    nick: str, chan: str, text: Annotated[str, Arg("What the app should do")]
) -> str:
    """Create a single page html web app on the fly with gpt"""

    history = get_or_create_history(
        gpt_messages_cache, chan, nick, MAX_USER_HISTORY_LENGTH
    )
    return create_web_app(text, history)


@hook.command("agiweb", "agiapp")
def agi_app(
    conn: IrcClient,
    nick: str,
    chan: str,
    text: Annotated[str, Arg("What the app should do")],
) -> str:
    """Create a single page html web app on the fly with gpt"""
    messages = generate_agi_history(conn, chan)
    return create_web_app(text, messages)


@hook.command("gpth", "gpthistory", "gptpaste", autohelp=False)
def gpt_paste_command(
    nick: str,
    chan: str,
    user: Annotated[
        str | None, Arg("Nick to paste the history of", kind="user")
    ] = None,
) -> str:
    """Pastes the GPT conversation history with [user] if specified."""

    if user:
        nick = user

    channick = (chan, nick)
    if channick in gpt_messages_cache:
        return upload_history(
            nick,
            list(gpt_messages_cache[channick]),
            f"{nick}'s GPT conversation in {chan}",
        )
    return (
        f"No conversation history for {nick}. Start a conversation with .gpt."
    )


@hook.command("gptcopy")
def gpt_copy_command(
    nick: str,
    chan: str,
    user: Annotated[str, Arg("Nick to copy the history of", kind="user")],
) -> str:
    """Copy another user's conversation history into yours, replacing your own."""

    return copy_history(
        gpt_messages_cache, chan, nick, user, MAX_USER_HISTORY_LENGTH
    )


@hook.command("gptclear", autohelp=False)
def gpt_clear_command(nick: str, chan: str) -> str:
    """- Clear the conversation cache."""
    return clear_history(gpt_messages_cache, chan, nick)


class _SummaryState:
    last_summary: str = ""


def summarize(
    messages: list[str],
    image: bool,
    nick: str,
    chan: str,
    bot,
    reply,
    what: str = "conversation",
    max_words: int | None = None,
) -> str | list[str] | None:
    if image:
        question_header = (
            f"Please convert the following {what} into an image prompt for a text generating model with only the main"
            " keywords separated by comma: \n```"
        )
    else:
        question_header = (
            f"Please summarize briefly the following {what}: \n```"
        )

    summarize_body = question_header + "\n".join(messages) + "\n```"

    if max_words:
        summarize_body += f"Use at most {max_words} words."

    try:
        response = get_completion(
            [Message(role="user", content=summarize_body)]
        )
    except requests.HTTPError as e:
        return f"Error: {e}"

    if image:
        api_key = bot.config.get_api_key("huggingface")
        if not api_key:
            return "error: missing api key for huggingface"

        client = HuggingFaceClient([api_key])
        inference = attempt_inference(
            client, summarize_body, ALIASES["image"].id, reply
        )
        if isinstance(inference, str):
            return formatting.truncate(inference, 420)
        processed = process_response(inference, chan, nick)
        if isinstance(processed, list):
            processed = " ".join(processed)
        return formatting.truncate(processed, 420)
    else:
        _SummaryState.last_summary = response
        return format_reply_lines(
            response,
            paste=lambda: upload_history(
                nick,
                [Message(role="assistant", content=response)],
                f"{nick}'s GPT summary in {chan}",
            ),
        )


@hook.command("summarize", "summary", autohelp=False)
def summarize_command(
    bot: CloudBot,
    event: CommandEvent,
    text: str,
    chan: str,
    nick: str,
    conn: IrcClient,
) -> str | list[str] | None:
    """[max words] [nicks] - Summarize the last chat messages, optionally only from some nicks"""
    image = False
    worcount = None
    if text.strip().lower() == "image":
        image = True

    args = text.split()
    worcount = None
    nicks = []
    for arg in args:
        if arg.strip().lower().isdigit():
            worcount = int(arg)
        else:
            nicks.append(arg.casefold())

    inner = []
    i = 0
    for name, _timestamp, msg in reversed(conn.history[chan]):
        if nicks and name.casefold() not in nicks:
            continue

        if msg.startswith("\x01ACTION"):
            mod_msg = msg[7:].strip(" \x01")
            fmt = "* {}: {}"
        else:
            mod_msg = msg
            fmt = "{}: {}"
        inner.append(fmt.format(name, mod_msg))
        i += 1
        if i >= MAX_SUMMARIZE_MESSAGES:
            break

    messages = list(reversed(inner))
    if not messages:
        event.reply("Nothing found in history to summarize")
        return None
    return summarize(
        messages, image, nick, chan, bot, event.reply, max_words=worcount
    )


@hook.command("sumsum", "sumsummarize", "sumsummary", autohelp=False)
def sumsum(
    bot: CloudBot, event: CommandEvent, nick: str, chan: str
) -> str | list[str] | None:
    """- Summarize the last summary"""
    if not _SummaryState.last_summary:
        return "No summary to summarize."
    return summarize(
        [_SummaryState.last_summary],
        False,
        nick,
        chan,
        bot,
        event.reply,
        what="text even more",
    )


agi_messages_cache: deque[tuple[float, str]] = deque(maxlen=AGI_HISTORY_LENGTH)


def generate_agi_history(conn, chan: str) -> list[Message]:
    prefix = conn.config["command_prefix"]

    inner: list[tuple[RoleType, float, str]] = []
    i = 0
    for name, timestamp, msg in reversed(conn.history[chan]):
        if msg.startswith("\x01ACTION"):
            mod_msg = msg[7:].strip(" \x01")
            fmt = "* {}: {}"
        else:
            mod_msg = msg
            fmt = "{}: {}"
        if mod_msg.startswith(prefix):
            continue
        inner.append(("user", timestamp, fmt.format(name, mod_msg)))
        i += 1
        if i >= AGI_HISTORY_LENGTH:
            break

    inner.extend(
        ("assistant", timestamp, msg) for timestamp, msg in agi_messages_cache
    )
    sorted_messages = sorted(inner, key=lambda x: x[1])
    messages = copy.deepcopy(sorted_messages)

    for msg in sorted_messages:
        role = msg[0]
        if role == "assistant":
            messages = messages[1:]
            agi_messages_cache.popleft()
        else:
            break

    messages.insert(
        0,
        (
            "user",
            -1,
            (
                "You are watching a conversation between multiple users in a chatroom and they can interact with you"
                " through the .agi command."
            ),
        ),
    )
    return [Message(role=role, content=text) for role, _, text in messages]


@hook.command("agipaste", autohelp=False)
def agi_paste_command(nick: str, conn: IrcClient, chan: str) -> str:
    """- Paste the AGI context window."""
    messages = generate_agi_history(conn, chan)
    return upload_history("", messages, f"AGI conversation in {chan}")


def agi_backend_completion(messages: list[Message]) -> str:
    """Run a completion on the backend .agi is currently pointed at
    (``.agimodel set``), using the same endpoint, model and key .agi uses."""
    backend = backends.active(bot)
    if backend is None:
        raise ValueError("no agent backend configured")
    api_key = resolve_config_path(bot, backend.api_key_config_path)
    if not api_key:
        raise ValueError(f"agent backend '{backend.name}' missing api key")

    headers = {"Content-Type": "application/json"}
    if backend.auth_header == "x-api-key":
        headers["X-API-Key"] = api_key
    else:
        headers["Authorization"] = f"Bearer {api_key}"

    json_data = {
        "model": backend.model,
        "messages": [message.as_dict() for message in messages],
    }
    url = backend.base_url.rstrip("/") + "/chat/completions"
    response = get_session().post(url, headers=headers, json=json_data)
    response.raise_for_status()
    return response.json()["choices"][0]["message"]["content"]


@hook.command("gpredict", "gptpredict", "gptpred", "predict")
def gpredict_command(
    chan: str,
    conn: IrcClient,
    user: Annotated[str, Arg("Nick to predict", kind="user")],
) -> str | list[str] | None:
    """Predict what the given user might say next based on their chat history."""
    if len(user.split()) > 1:
        return "Error: Only one nick can be provided."

    target_nick = user.casefold()
    messages = []
    was_user_in_history = False
    for name, _timestamp, msg in reversed(conn.history[chan]):
        if msg.startswith("."):
            continue
        if msg.startswith("\x01ACTION"):
            mod_msg = msg[7:].strip(" \x01")
        else:
            mod_msg = msg

        if name.casefold() == target_nick:
            messages.append(Message(role="assistant", content=mod_msg))
            was_user_in_history = True
        else:
            messages.append(
                Message(role="user", content=f"{name} said: {mod_msg}")
            )

        if len(messages) >= AGI_HISTORY_LENGTH:
            break

    if not was_user_in_history or not messages:
        return f"No chat history found for {user}."

    messages.reverse()
    messages.insert(
        0,
        Message(
            role="user",
            content=(
                "You are in a conversation with multiple people in a chat. Try to behave relaxed, casual and in"
                " character like another user."
            ),
        ),
    )
    messages.append(
        Message(
            role="user",
            content=f"Continue the conversation responding as {target_nick}. Make sure to stay in character.",
        )
    )
    try:
        response = agi_backend_completion(messages)
    except (requests.HTTPError, ValueError, KeyError) as e:
        return f"Error: {e}"

    lines = [f"<{target_nick}> {line}" for line in response.split("\n")]
    return lines


def edit_wiki(
    bot,
    reply,
    chan: str,
    nick: str,
    prompt: str,
    history: deque[Message] | list[Message],
) -> str:
    user = bot.config.get_api_key("wiki_username")
    history.append(
        Message(
            role="user",
            content=prompt
            + "\nOutput the result as a mediawiki code block meant for a wiki page. Make sure to use mediawiki markup"
            " or html tags that mediawiki supports in the code block.",
        )
    )
    try:
        response = get_completion(list(history))
    except requests.HTTPError as e:
        return f"Error: {e}"

    code_blocks = detect_code_blocks(response)
    if not code_blocks:
        return "No code block found in the response. Try .gptclear or see what happened with .gptpaste."

    wiki_text = code_blocks[0].strip()
    if not wiki_text:
        return "Error: No text found in the response."

    match = re.search(r"^=+\s*(.*?)\s*=+", wiki_text, re.MULTILINE)
    if match:
        title = match.group(1).strip()
    else:
        return "Error: No title found in the response."

    site = pywikibot.Site(url=WIKI_APIS[WIKI], user=user)
    page = pywikibot.Page(site, title)

    if page.exists():
        reply(f"Editing page at {page.full_url()} ...")
        history[-1].content = (
            f"Please edit the following page content:\n```mediawiki\n{page.text}\n```\n\n{wiki_text}\n"
            + history[-1].content
        )
        try:
            response = get_completion(list(history))
        except requests.HTTPError as e:
            return f"Error: {e}"

        history.append(Message(role="assistant", content=response))
        code_blocks = detect_code_blocks(response)
        if not code_blocks:
            return "No code block found in the response. Try .gptclear or see what happened with .gptpaste."

        wiki_text = code_blocks[0].strip()
        if not wiki_text:
            return "Error: No text found in the response."
    else:
        reply(f"Creating page {page.full_url()} ...")
        history.append(Message(role="assistant", content=response))

    error = "Unknown error"
    for _ in range(3):
        page.text = wiki_text
        try:
            page.save("Edited by GPT bot from irc")
            break
        except Exception as e:
            importlib.reload(pywikibot)
            patch_input(bot.config.get_api_key("wiki_password"))
            site = pywikibot.Site(url=WIKI_APIS[WIKI], user=user)
            page = pywikibot.Page(site, title)
            error = str(e)
    else:
        return f"Error: {error}"

    return search(WIKI, title, chan, nick)


@hook.command("gptwiki")
def gptwiki(
    bot: CloudBot,
    event: CommandEvent,
    chan: str,
    nick: str,
    text: Annotated[str, Arg("What the wiki page should say")],
) -> list[str] | str:
    """Create or edit a wiki page on demand from AI prompt"""
    history = get_or_create_history(
        gpt_messages_cache, chan, nick, MAX_USER_HISTORY_LENGTH
    )
    return edit_wiki(bot, event.reply, chan, nick, text, history)


@hook.command("gptsummarize", "gptsum", "gpts")
def gptsummarize(
    chan: str,
    nick: str,
    url: Annotated[str, Arg("Page to summarize")],
) -> list[str] | str:
    """Summarizes the contents of the given url. Can also be youtube urls or anything supported by https://github.com/microsoft/markitdown"""
    parsed_url = urlparse(url)
    if not (parsed_url.scheme and parsed_url.netloc):
        return "Error: Invalid URL provided. Please provide a valid URL to summarize."

    prompt = None

    if youtube_re.search(parsed_url.geturl()):
        info = get_video_info(get_client(), parsed_url.geturl())
        if info["transcript"]:
            prompt = f"Please summarize the contents of the YouTube video '{info['title']}':\n{info['transcript']}\n\n"

    if prompt is None:
        md = MarkItDown()
        try:
            result = md.convert(parsed_url.geturl(), timeout=15)
        except Exception as e:
            return f"Error: {e}"
        if not result.markdown:
            return "Error: Failed to read and convert the source. Make sure it is a supported url"
        prompt = f"Please briefly summarize the contents of the following text:\n{result.markdown}\n\n"

    history = get_or_create_history(
        gpt_messages_cache, chan, nick, MAX_USER_HISTORY_LENGTH
    )
    history.append(Message(role="user", content=prompt))
    try:
        response = get_completion(list(history))
    except requests.HTTPError as e:
        return f"Error: {e}"

    history.append(Message(role="assistant", content=response))
    return truncate_or_paste(
        response,
        nick,
        list(history),
        f"{nick}'s GPT conversation in {chan}",
        prefix="Summary: ",
    )
