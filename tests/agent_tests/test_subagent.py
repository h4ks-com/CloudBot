from types import SimpleNamespace

import pytest

from cloudbot.agent import backends, subagent


def _bot():
    config = {
        "plugins": {
            "agent": {
                "enabled": True,
                "backends": {
                    "z_ai": {
                        "base_url": "https://z.example/v1",
                        "model": "glm-5.3-flash",
                        "api_key_config_path": "z_ai",
                    },
                    "claude": {
                        "base_url": "https://anthropic.example/v1",
                        "model": "claude-haiku-5-5",
                        "api_key_config_path": "claude",
                    },
                },
            }
        }
    }
    return SimpleNamespace(
        config=SimpleNamespace(get=config.get, get_api_key=lambda name: "k")
    )


@pytest.fixture
def ran(monkeypatch):
    calls = []

    async def fake_run(agent, prompt, *, run_config, **kwargs):
        calls.append(run_config)
        return SimpleNamespace(final_output="done")

    monkeypatch.setattr("cloudbot.agent.subagent.Runner.run", fake_run)
    backends._override = None
    yield calls
    backends._override = None


async def _run(bot, settings):
    return await subagent.run_subagent(
        bot,
        agent=SimpleNamespace(name="video"),
        prompt="p",
        max_turns=1,
        timeout_s=5,
        settings=settings,
    )


@pytest.mark.asyncio
async def test_a_pinned_subagent_ignores_the_active_backend(ran):
    bot = _bot()
    await _run(bot, {"backend": "claude", "model": "claude-haiku-5-5"})
    model = ran[0].model
    assert model.model == "claude-haiku-5-5"
    assert model._client.base_url.host == "anthropic.example"


@pytest.mark.asyncio
async def test_an_unpinned_subagent_follows_the_active_backend(ran):
    bot = _bot()
    backends.set_active(bot, "claude")
    await _run(bot, {})
    assert ran[0].model == "claude-haiku-5-5"


@pytest.mark.asyncio
async def test_following_the_agent_ignores_a_model_meant_for_another_backend(
    ran,
):
    bot = _bot()
    backends.set_active(bot, "claude")
    await _run(bot, {"backend": "agent", "model": "glm-5.3"})
    assert ran[0].model == "claude-haiku-5-5"


@pytest.mark.asyncio
async def test_a_pinned_backend_that_does_not_exist_fails(ran):
    with pytest.raises(subagent.SubagentError, match="not configured"):
        await _run(_bot(), {"backend": "gpt9"})
    assert not ran


def _end_with_tool_call_text(monkeypatch, tools_used):
    async def fake_run(agent, prompt, *, hooks, **kwargs):
        for name in tools_used:
            await hooks.on_tool_start(None, agent, SimpleNamespace(name=name))
        return SimpleNamespace(
            final_output='Searching.\n\n<invoke name="video_search_youtube">'
        )

    monkeypatch.setattr("cloudbot.agent.subagent.Runner.run", fake_run)


@pytest.mark.asyncio
async def test_a_run_that_only_wrote_tool_calls_as_text_fails(monkeypatch):
    _end_with_tool_call_text(monkeypatch, [])
    with pytest.raises(subagent.SubagentError, match="tool calls as text"):
        await _run(_bot(), {"backend": "claude"})


@pytest.mark.asyncio
async def test_tool_call_text_is_cut_from_the_answer(monkeypatch):
    _end_with_tool_call_text(monkeypatch, ["video_compose"])
    assert await _run(_bot(), {"backend": "claude"}) == "Searching."
