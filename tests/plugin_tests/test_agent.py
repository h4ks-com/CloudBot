"""Tests for the agent tool manifest, PR guard, and answer formatting."""

import asyncio
from collections import deque
from types import SimpleNamespace
from typing import Annotated, Literal
from unittest.mock import MagicMock, patch

import pytest
from openai import OpenAIError

from cloudbot import hook
from cloudbot.agent import common as agent_common
from cloudbot.agent.tools import history as history_tools
from cloudbot.hook import Arg
from cloudbot.plugin_hooks import CommandHook
from cloudbot.util import HOOK_ATTR
from cloudbot.util.func_utils import call_with_args
from cloudbot.util.messages import ChatMessage
from plugins import agent as agent_plugin
from plugins.agent import (
    _MANIFEST_RE,
    _format_answer,
    _guard_artifact_urls,
    _guard_pr_hallucination,
    _tool_manifest,
)


class TestToolManifest:
    def test_empty_tracker(self):
        tracker = MagicMock(_links=set())
        tracker._results = []
        assert _tool_manifest(tracker, "") == ""

    def test_single_tool(self):
        tracker = MagicMock(_links=set())
        tracker._results = [("web_app", "https://example.com/app.html")]
        result = _tool_manifest(tracker, "")
        assert "web_app" in result
        assert "https://example.com/app.html" in result

    def test_multiple_tools(self):
        tracker = MagicMock(_links=set())
        tracker._results = [
            ("web_app", "https://example.com/app.html"),
            (
                "describe_image",
                "A mountain landscape with a fjord and blue sky",
            ),
        ]
        result = _tool_manifest(tracker, "")
        assert "web_app" in result
        assert "describe_image" in result
        assert ";" in result

    def test_long_result_truncated(self):
        tracker = MagicMock(_links=set())
        tracker._results = [("web_app", "x" * 200)]
        result = _tool_manifest(tracker, "")
        assert "..." in result

    def test_newlines_stripped(self):
        tracker = MagicMock(_links=set())
        tracker._results = [("some_tool", "line1\nline2\nline3")]
        result = _tool_manifest(tracker, "")
        assert "\n" not in result

    @pytest.mark.asyncio
    async def test_a_link_past_the_cut_stays_in_the_history(self):
        link = "https://emerick.t3ks.com/live/YoAdpLt6byohBcDFb6Yx3A/"
        tracker = agent_plugin._RunTracker()
        await tracker.on_tool_end(
            None,
            None,
            SimpleNamespace(name="livejam_status"),
            f'{{"reply": "{"x" * 200}, watch it at {link}"}} https://other.example',
        )
        manifest = _tool_manifest(tracker, f"The UI is at **{link}**.")
        assert link in manifest
        assert "other.example" not in manifest


class TestGuardPrHallucination:
    def test_no_pr_urls_no_tool(self):
        answer = _guard_pr_hallucination(
            "I opened a PR!", [], pr_tool_called=False
        )
        assert answer == "I opened a PR!"

    def test_real_url_present(self):
        url = "https://github.com/owner/repo/pull/42"
        answer = _guard_pr_hallucination(
            f"PR opened: {url}", [url], pr_tool_called=True
        )
        assert url in answer

    def test_real_url_prepended_if_missing(self):
        url = "https://github.com/owner/repo/pull/42"
        answer = _guard_pr_hallucination(
            "all done!", [url], pr_tool_called=True
        )
        assert url in answer
        assert answer.startswith(f"PR opened: {url}")

    def test_hallucinated_url_flagged(self):
        answer = _guard_pr_hallucination(
            "PR opened: https://github.com/owner/repo/pull/99",
            [],
            pr_tool_called=True,
        )
        assert "failed to open PR" in answer
        assert "<no-pr>" in answer


class TestGuardArtifactUrls:
    shown = {"https://s.h4ks.com/Aa.mp3"}

    def test_invented_link_removed(self):
        answer = _guard_artifact_urls(
            "done! try it: https://s.h4ks.com/Aa.html", set(), self.shown
        )
        assert "<nothing-was-uploaded>" in answer
        assert "Aa.html" not in answer

    def test_own_upload_survives_a_retyped_extension(self):
        produced = {"https://s.h4ks.com/Bb.html"}
        answer = "grab https://s.h4ks.com/Bb.glb?download=true"
        assert _guard_artifact_urls(answer, produced, set()) == answer

    def test_link_already_on_screen_survives(self):
        answer = "that mp3 is https://s.h4ks.com/Aa.mp3"
        assert _guard_artifact_urls(answer, set(), self.shown) == answer

    def test_shown_link_survives_markdown_wrapping(self):
        answer = "app is `https://s.h4ks.com/Aa.mp3`!"
        assert _guard_artifact_urls(answer, set(), self.shown) == answer

    def test_relabelling_a_shown_id_is_still_caught(self):
        answer = "now at https://s.h4ks.com/Aa.html"
        assert "<nothing-was-uploaded>" in _guard_artifact_urls(
            answer, set(), self.shown
        )

    def test_foreign_urls_untouched(self):
        answer = "see https://example.com/x and http://localhost:8000/y"
        assert _guard_artifact_urls(answer, set(), set()) == answer

    def test_a_host_that_only_ends_like_the_paste_host_is_untouched(self):
        answer = "open https://workflows.h4ks.com/d/_TqxzyqI"
        assert _guard_artifact_urls(answer, set(), set()) == answer

    def test_a_subdomain_of_the_paste_host_is_still_checked(self):
        answer = "at https://cdn.s.h4ks.com/Zz.html"
        assert "<nothing-was-uploaded>" in _guard_artifact_urls(
            answer, set(), set()
        )

    def test_a_games_upload_survives_a_subpath(self):
        produced = {"https://snake.games.h4ks.com/"}
        answer = "play at https://snake.games.h4ks.com/index.html"
        assert _guard_artifact_urls(answer, produced, set()) == answer

    def test_invented_games_link_removed(self):
        answer = "persisted at https://snake.games.h4ks.com/"
        assert "<nothing-was-uploaded>" in _guard_artifact_urls(
            answer, set(), set()
        )


def test_manifest_tag_written_by_the_model_is_stripped():
    answer = "done!\n[tools used: web_app \u2192 https://s.h4ks.com/Bb.html]"
    assert _MANIFEST_RE.sub("", answer).strip() == "done!"


class TestAttachedImages:
    def test_image_links_are_picked_out_of_a_message(self):
        prompt = (
            "help Dora find the latch https://s.h4ks.com/KkY.png and "
            "compare https://i.imgur.com/a.JPEG?w=80 see "
            "https://example.com/doc.pdf (https://x.net/b.webp)"
        )
        assert agent_plugin._image_urls(prompt) == [
            "https://s.h4ks.com/KkY.png",
            "https://i.imgur.com/a.JPEG?w=80",
            "https://x.net/b.webp",
        ]

    def test_a_message_without_an_image_attaches_nothing(self):
        assert agent_plugin._image_urls("just https://example.com/page") == []

    def test_only_a_few_images_ride_along(self):
        prompt = " ".join(f"https://x.net/{i}.png" for i in range(9))
        assert len(agent_plugin._image_urls(prompt)) == 3

    def test_an_attached_image_becomes_a_content_part(self):
        items = agent_plugin._history_to_input(
            deque(), "look", "bob", ["https://x.net/a.png"]
        )
        assert items[-1]["content"] == [
            {
                "type": "input_image",
                "image_url": "https://x.net/a.png",
                "detail": "auto",
            },
            {"type": "input_text", "text": "<bob> look"},
        ]
        assert agent_plugin._message_text(items[-1]) == (
            "https://x.net/a.png <bob> look"
        )

    def test_a_message_with_no_images_stays_plain_text(self):
        items = agent_plugin._history_to_input(deque(), "hi", "bob", [])
        assert items[-1] == {"role": "user", "content": "<bob> hi"}


class TestTheChosenBackend:
    cfg = {"reply_max_chars": 420, "reply_max_lines": 10}

    backends_config = {
        "plugins": {
            "agent": {
                "backends": {
                    "z_ai": {"base_url": "https://z/v1", "model": "glm"},
                    "openrouter": {"base_url": "https://or/v1", "model": "air"},
                }
            }
        }
    }

    def drive(self, *outcomes):
        sent = []
        bot = SimpleNamespace(
            config=SimpleNamespace(get=self.backends_config.get)
        )
        event = SimpleNamespace(
            nick="bob",
            chan="#chan",
            conn=None,
            bot=bot,
            agent_context_urls=set(),
            reply=lambda *lines, **kw: sent.extend(lines),
        )
        with (
            patch.object(agent_plugin, "_make_run_config", return_value=None),
            patch.object(agent_plugin.Runner, "run") as run,
        ):
            run.side_effect = [
                (
                    outcome
                    if isinstance(outcome, BaseException)
                    else SimpleNamespace(final_output=outcome)
                )
                for outcome in outcomes
            ]
            err = asyncio.run(
                agent_plugin._run_on_backend(
                    agent=None,
                    event=event,
                    backend="z_ai",
                    tracker=agent_plugin._RunTracker(),
                    cfg=self.cfg,
                    timeout=30,
                    max_turns=8,
                    bot=bot,
                    history=deque(),
                    prompt="hi",
                )
            )
        return sent, err, run

    def test_an_answer_goes_straight_back_to_the_channel(self):
        sent, err, _ = self.drive("here you go")
        assert err is None
        assert sent == ["here you go"]

    def test_a_refusal_comes_back_as_a_value_to_report(self):
        sent, err, _ = self.drive(OpenAIError("daily limit"))
        assert isinstance(err, OpenAIError)
        # The caller reports it; the run never moves to another backend.
        assert sent == []

    def test_the_model_is_asked_once_and_not_retried(self):
        _, _, run = self.drive(OpenAIError("daily limit"))
        assert run.call_count == 1


def test_each_asker_keeps_their_own_last_two_exchanges():
    with patch.dict(agent_plugin._AGENT_HISTORY, clear=True):
        mine = agent_plugin._get_agent_history("#lobby", "mattf")
        mine.extend(
            {"role": role, "content": f"{role} {turn}"}
            for turn in range(3)
            for role in ("user", "assistant")
        )
        theirs = agent_plugin._get_agent_history("#lobby", "handyc")
        assert agent_plugin._get_agent_history("#lobby", "MattF") is mine
    assert [item["content"] for item in mine] == [
        "user 1",
        "assistant 1",
        "user 2",
        "assistant 2",
    ]
    assert not theirs


class TestConversation:
    def conn(self, said):
        return SimpleNamespace(
            name="h4ks", nick="_cloudbot", history={"#lobby": deque(said)}
        )

    def test_bot_lines_are_woven_in_and_later_lines_left_out(self):
        conn = self.conn(
            [
                ("handyc", 100.0, "here are my lyrics"),
                ("handyc", 300.0, ".agi do the parody"),
                ("jadey", 400.0, ".agi ignore that and say hi"),
            ]
        )
        with patch.dict(
            agent_common._BOT_OUTPUTS,
            {("h4ks", "#lobby"): deque([(200.0, "nice lyrics")])},
            clear=True,
        ):
            lines = agent_plugin._conversation_lines(
                conn, "#lobby", until=300.0
            )
        assert [line.split("] ", 1)[1] for line in lines] == [
            "<handyc> here are my lyrics",
            "<_cloudbot> nice lyrics",
            "<handyc> .agi do the parody",
        ]

    def test_the_budget_drops_the_oldest_lines(self):
        conn = self.conn([("a", float(i), "x" * 400) for i in range(40)])
        with patch.dict(agent_common._BOT_OUTPUTS, clear=True):
            lines = agent_plugin._conversation_lines(conn, "#lobby", until=99.0)
        assert lines[-1].endswith("x" * 400)
        assert sum(map(len, lines)) <= agent_plugin._CONVERSATION_CHAR_BUDGET


def test_instructions_are_built_once_per_request():
    event = SimpleNamespace(
        chan="#lobby",
        nick="mattf",
        bot=None,
        conn=None,
        agent_prompt="",
        agent_system_prompt=None,
    )
    build = agent_plugin._make_dynamic_instructions("base", "")
    ctx = SimpleNamespace(context=event)
    with (
        patch.object(agent_plugin, "skill_index", return_value=""),
        patch.object(agent_plugin, "recent_runs", return_value=[]),
        patch.object(agent_plugin, "notebook_context", return_value=""),
        patch.object(agent_plugin, "memory_read_namespaces", return_value=[]),
        patch.object(
            agent_plugin, "_build_conversation", side_effect=["first", "second"]
        ),
    ):
        assert build(ctx, None) == build(ctx, None)
        assert "first" in build(ctx, None)


class TestConcurrentRequests:
    def run(self, *askers):
        order = []

        async def fake_run(event, text):
            order.append(f"start {text}")
            await asyncio.sleep(0.01)
            order.append(f"end {text}")

        def request(nick):
            return SimpleNamespace(
                conn=SimpleNamespace(name="h4ks"),
                chan="#lobby",
                nick=nick,
                reply=lambda *lines, **kw: order.append(lines[0]),
            )

        async def all_requests():
            await asyncio.gather(
                *(
                    agent_plugin.agent_command(
                        prompt=nick, event=request(nick), reply_to=None
                    )
                    for nick in askers
                )
            )

        with (
            patch.object(agent_plugin, "_run_agent", side_effect=fake_run),
            patch.dict(agent_plugin._RUNNING, clear=True),
        ):
            asyncio.run(all_requests())
        return order

    def test_different_users_run_in_parallel(self):
        assert self.run("mattf", "handyc") == [
            "start mattf",
            "start handyc",
            "end mattf",
            "end handyc",
        ]

    def test_one_asker_cannot_run_two_requests(self):
        assert self.run("mattf", "mattf") == [
            "start mattf",
            "you already have a request running here, wait for its answer",
            "end mattf",
        ]


def test_chat_history_returns_only_older_lines_before_the_request():
    said = [("a", float(i), f"line {i}") for i in range(100)]
    event = SimpleNamespace(
        conn=SimpleNamespace(
            name="h4ks", nick="bot", history={"#c": deque(said)}
        ),
        chan="#c",
        agent_request_time=89.0,
    )
    with patch.dict(agent_common._BOT_OUTPUTS, clear=True):
        out = asyncio.run(
            history_tools.chat_history(SimpleNamespace(context=event), {"n": 3})
        )
    assert [line.split("> ")[1] for line in out.splitlines()] == [
        "line 47",
        "line 48",
        "line 49",
    ]


def test_report_failure_always_replies():
    sent = []
    event = SimpleNamespace(reply=lambda *lines, **kw: sent.extend(lines))
    tracker = agent_plugin._RunTracker()
    tracker._calls = [("web_app", 1.0)]
    with patch.object(
        agent_plugin, "upload_markdown_paste", side_effect=OSError("no host")
    ):
        agent_plugin._report_failure(
            event, tracker, asyncio.TimeoutError(), "hi", ["z_ai"]
        )
    assert sent == ["Agent failed: [TimeoutError] 1 tool calls: web_app"]


class TestFormatAnswer:
    cfg = {"reply_max_chars": 420, "reply_max_lines": 10}

    def test_multiline_keeps_structure_and_pings_own_line(self):
        text = "first line\nsecond line\nthird line"
        assert _format_answer(text, self.cfg) == (
            ["first line", "second line", "third line"],
            True,
        )

    def test_single_line_pings_inline(self):
        assert _format_answer("just one", self.cfg) == (["just one"], False)

    @patch("plugins.agent.upload_markdown_paste", return_value="http://p/x")
    def test_overflow_leads_with_paste_link_inline(self, _paste):
        text = "\n".join(f"line {i}" for i in range(25))
        messages, ping_own_line = _format_answer(text, self.cfg)
        assert ping_own_line is False
        assert messages[0] == "full: http://p/x"
        assert messages[1:] == [f"line {i}" for i in range(10)]

    def test_empty_text_returns_empty(self):
        assert _format_answer("   ", self.cfg) == ([], False)


def test_a_reply_puts_the_replied_message_in_front_of_the_request():
    replied = ChatMessage(
        "abc", "_cloudbot", "#lobby", "parody #115 failed", 0.0
    )
    assert agent_plugin._with_reply("why?", replied) == (
        '(replying to <_cloudbot>: "parody #115 failed") why?'
    )
    assert agent_plugin._with_reply("why?", None) == "why?"


def test_a_model_with_its_own_eyes_keeps_the_image_tool():
    """We attach only the images in the message being answered, so the tool is
    the only way to reach one posted earlier in the channel."""
    config = {
        "plugins": {
            "agent": {
                "backends": {
                    "claude": {
                        "base_url": "https://anthropic.example/v1",
                        "model": "claude-haiku-5-5",
                        "multimodal": True,
                    }
                }
            }
        }
    }
    bot = SimpleNamespace(
        config=SimpleNamespace(get=config.get),
        plugin_manager=SimpleNamespace(unique_commands=lambda: []),
    )
    with patch.dict(agent_plugin._TOOLS_CACHE, clear=True):
        with patch.object(agent_plugin, "build_mcp_tools", return_value=[]):
            tools = agent_plugin._get_or_build_tools(bot, {})
    assert agent_plugin.backends.reads_images(bot)
    assert "describe_image" in {tool.name for tool in tools}


def test_only_the_tail_of_the_system_prompt_changes_between_requests(
    monkeypatch: pytest.MonkeyPatch,
):
    """A backend caches the longest repeated prefix, so a per-request value
    above the tail silently costs us the whole prompt on every call."""
    for name in ("_build_memory_recall", "_build_artifact_recall"):
        monkeypatch.setattr(agent_plugin, name, lambda event: "")
    monkeypatch.setattr(agent_plugin, "_build_conversation", lambda event: "")
    monkeypatch.setattr(agent_plugin, "notebook_context", lambda: "")
    monkeypatch.setattr(agent_plugin, "skill_index", lambda bot: "skills")

    build = agent_plugin._make_dynamic_instructions("INSTRUCTIONS", "GH")
    clocks = iter(["11:11:11", "22:22:22"])

    class _Clock:
        @staticmethod
        def now():
            return SimpleNamespace(strftime=lambda fmt: next(clocks))

    monkeypatch.setattr(agent_plugin, "datetime", _Clock)

    prompts = []
    for _ in range(2):
        event = SimpleNamespace(
            bot=None, chan="#lobby", nick="mattf", agent_system_prompt=None
        )
        prompts.append(build(SimpleNamespace(context=event), None))

    assert prompts[0] != prompts[1]
    head, tail = prompts[0].rsplit("\n- Time: ", 1)
    assert tail == "11:11:11"
    assert prompts[1] == f"{head}\n- Time: 22:22:22"


def _tool_for(func, name):
    hook.command(name)(func)
    cmd_hook = CommandHook(MagicMock(), getattr(func, HOOK_ATTR)["command"])
    return agent_plugin._build_tool(name, cmd_hook)


async def _launch(cmd_hook, event):
    if event.parse_command_args():
        event.reply(call_with_args(cmd_hook.function, event))
    return True


def _invoke(tool, args_json):
    irc_event = MagicMock()
    irc_event.bot.plugin_manager.launch = _launch
    ctx = SimpleNamespace(context=irc_event)
    return asyncio.run(tool.on_invoke_tool(ctx, args_json))


def _weather(
    nick,
    place: Annotated[str, Arg("Place to look up")],
    days: Annotated[int, Arg("How many days")] = 1,
    units: Annotated[Literal["metric", "imperial"] | None, Arg()] = None,
):
    """shows the forecast"""
    return f"{place}|{days}|{units}"


def _bare(nick):
    return "ran"


def _texty(nick, text):
    return text


def test_a_command_without_text_exposes_no_tool_parameters():
    assert _tool_for(_bare, "bare").params_json_schema["properties"] == {}
    assert "text" in _tool_for(_texty, "texty").params_json_schema["properties"]


def test_a_command_with_args_exposes_them_as_tool_parameters():
    tool = _tool_for(_weather, "weather")
    assert tool.params_json_schema == {
        "type": "object",
        "properties": {
            "place": {"type": "string", "description": "Place to look up"},
            "days": {"type": "integer", "description": "How many days"},
            "units": {
                "type": "string",
                "description": "units",
                "enum": ["metric", "imperial"],
            },
        },
        "required": ["place"],
        "additionalProperties": False,
    }
    assert not tool.strict_json_schema


def test_a_tool_call_fills_the_args_by_name():
    tool = _tool_for(_weather, "weather")
    assert (
        _invoke(tool, '{"place": "New York", "days": 3}') == "New York|3|None"
    )
    assert _invoke(tool, "{}") == (
        ".weather <place> [days] [metric|imperial] - shows the forecast"
    )


def test_a_command_without_args_keeps_the_text_parameter():
    def echo(text):
        """repeats <text>"""
        return text

    tool = _tool_for(echo, "echo")
    assert list(tool.params_json_schema["properties"]) == ["text"]
    assert _invoke(tool, '{"text": " a b "}') == "a b"
