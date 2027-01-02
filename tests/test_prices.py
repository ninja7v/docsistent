"""What calls cost, and the limit that --max-cost sets."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_backends import ANSWERS, GOOD, SCHEMA, TEXT, agent, lines, reply, server  # noqa: F401

from docsistent import agents, prices
from docsistent.llm import LLM, LLMError, Unavailable
from docsistent.models import MODELS, known, plain
from docsistent.prices import Price, Usage

PRICES = {name: m.price for name, m in MODELS.items()}


def test_the_list_of_models_makes_sense():
    assert len({plain(name) for name in MODELS}) == len(MODELS) > 30
    for name, m in MODELS.items():
        p = m.price
        assert m.input_tokens >= 100_000 and isinstance(m.images, bool), name
        assert 0 < p.input < p.output and (p.cached or 0) < p.input <= (p.written or p.input), name
        assert bool(p.long) == bool(p.above) and (not p.long or p.long.input > p.input), name


@pytest.mark.parametrize("name", ["openai/gpt-6.2-sol", "gpt-6-2-sol", "GPT-6.2-sol:batch", "gpt-6.2-sol-2026-11-03"])
def test_names_of_models(name):
    assert known(name) is MODELS["gpt-6.2-sol"]
    assert known("gpt-6.2-solar") is known(None) is None


def test_cost_of_tokens():
    p = Price(2, 10, 0.2, 2.5, 1000, Price(4, 20))
    assert p.of(Usage(1000, 100, 0, 0)) == pytest.approx((2000 + 1000) / 1e6)
    assert p.of(Usage(1000, 0, 400, 100)) == pytest.approx((400 * 0.2 + 100 * 2.5 + 500 * 2) / 1e6)
    assert p.of(Usage(1000, 0, 400)) == pytest.approx((400 * 0.2 + 600 * 2.5) / 1e6)  # all may have been written
    assert p.of(Usage(1001, 1, 500)) == pytest.approx((1001 * 4 + 20) / 1e6)  # long prompts cost more as a whole


@pytest.mark.parametrize(
    "usage, expected",
    [
        ({"prompt_tokens": 9, "completion_tokens": 2, "total_tokens": 11}, Usage(9, 2)),
        ({"prompt_tokens": 9, "completion_tokens": 2, "total_tokens": 31}, Usage(9, 22)),  # with thinking
        ({"prompt_tokens": 9, "prompt_tokens_details": {"cached_tokens": 4}}, Usage(9, 0, 4)),
        (
            {"prompt_tokens": 9, "prompt_tokens_details": {"cached_tokens": None, "cache_write_tokens": 3}},
            Usage(9, 0, 0, 3),
        ),
        ({"prompt_tokens": 9, "prompt_cache_hit_tokens": 5}, Usage(9, 0, 5)),  # DeepSeek
        ({"prompt_tokens": 9, "cost": 0.5}, Usage(9, 0, cost=0.5)),  # OpenRouter
        (
            {"prompt_tokens": 9, "cost": 0.5, "is_byok": True, "cost_details": {"upstream_inference_cost": 2}},
            Usage(9, 0, cost=2.5),
        ),
        ({"prompt_tokens": 9, "cost": "x", "prompt_tokens_details": []}, Usage(9, 0)),
        ({}, None),
        (None, None),
        ({"prompt_tokens": None}, None),
    ],
)
def test_usage_of_chat_apis(usage, expected):
    assert prices.from_chat(usage) == expected


def test_chat_api_cost_and_limit(server, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    server["replies"] = [reply(tokens=100_000)]
    llm = LLM("openai", "gpt-6.2-sol", tmp_path, server["url"], max_cost=0.4)
    assert llm.ask("s", "1", SCHEMA, stage="read") == GOOD
    assert llm.cost == pytest.approx((100_000 * 2.5 + 7 * 10) / 1e6) and llm.stage_cost == {"read": llm.cost}
    assert not llm.estimated
    llm.ask("s", "2", SCHEMA)
    with pytest.raises(Unavailable, match=r"limit of \$0.40 \(--max-cost\) is reached"):
        llm.ask("s", "3", SCHEMA)
    assert llm.ask("s", "1", SCHEMA) == GOOD and len(server["requests"]) == 2  # saved answers are free


def test_answers_that_cannot_be_used_cost_too(server):  # noqa: F811
    llm = LLM("openai-compatible", "m", None, server["url"], price=Price(1, 1), max_cost=9)
    server["replies"] = [reply(finish="length"), reply("no JSON")]
    with pytest.raises(LLMError, match="JSON"):
        llm.ask("s", "p", SCHEMA)
    assert llm.cost == pytest.approx(2 * 1007 / 1e6) and llm._running == 0


def test_answers_without_usage_are_estimated(server):  # noqa: F811
    status, data = reply()
    server["replies"] = [(status, {k: v for k, v in data.items() if k != "usage"})]
    llm = LLM("openai-compatible", "m", None, server["url"], price=Price(1, 1))
    assert llm.ask("s", "p" * 9999, SCHEMA) == GOOD
    assert llm.estimated and llm.cost > 10_000 / 1e6 and llm.tokens == [0, 0]
    before = llm.cost
    long = reply(json.dumps(GOOD | {"x": "y" * 9000}))[1]["choices"]
    server["replies"] = [(status, {"choices": long})]
    llm.ask("s", "q" * 9999, SCHEMA)
    assert llm.cost - before > before + 3000 / 1e6  # a longer answer costs more


@pytest.mark.parametrize("usage", [[1], "x", 5, {"prompt_tokens": "9"}, {"prompt_tokens": 9, "completion_tokens": {}}])
def test_odd_reports_do_not_stop_the_check(server, usage):  # noqa: F811
    status, data = reply()
    server["replies"] = [(status, data | {"usage": usage})]
    llm = LLM("openai-compatible", "m", None, server["url"], price=Price(1, 1))
    assert llm.ask("s", "p", SCHEMA) == GOOD and llm.cost > 0


def test_short_questions_to_a_model_in_the_cloud_cost_too(server):  # noqa: F811
    chances = [{"top_logprobs": [{"token": "yes", "logprob": -0.1}]}]
    server["replies"] = [(200, {"logprobs": chances})]
    llm = LLM("ollama", "big:cloud", None, server["url"], price=Price(1, 1))
    assert llm.odds("s", "p") > 0 and llm.cost > 0
    llm = LLM("ollama", "small", None, server["url"])
    assert llm.odds("s", "p") > 0 and not llm.cost and not llm.estimated


def test_answers_that_do_not_arrive_are_estimated(server, monkeypatch):  # noqa: F811
    monkeypatch.setattr("docsistent.chat.TIMEOUT", 0.2)
    wait = threading.Event()
    llm = LLM("openai-compatible", "m", None, server["url"], price=Price(1, 1))

    class Slow(list):
        def __getitem__(self, i):
            wait.wait(1)
            return reply()

    server["replies"] = Slow([0])
    with pytest.raises(LLMError, match="did not finish"):
        llm.ask("s", "p", SCHEMA)
    wait.set()
    assert llm.estimated and llm.cost > 0


def test_a_call_that_alone_passes_the_limit_is_not_started(server):  # noqa: F811
    server["replies"] = [reply()]
    llm = LLM("openai-compatible", "m", None, server["url"], price=Price(5, 5), max_cost=0.5)
    assert [prices.shown(x) for x in (0, 0.0012, 0.01, 2.5)] == ["$0.00", "$0.0012", "$0.01", "$2.50"]
    with pytest.raises(Unavailable, match=r"costs \$1.00 or more"):
        llm.ask("", "x" * 1_000_000, SCHEMA)
    assert llm.ask("s", "short", SCHEMA) == GOOD and len(server["requests"]) == 1


def test_calls_at_the_same_time_count_for_the_limit(server):  # noqa: F811
    server["replies"] = [reply()]
    llm = LLM("openai-compatible", "m", None, server["url"], price=Price(1, 1), max_cost=0.5)
    started, refused, go = [], [], threading.Event()

    def slow(*a):
        started.append(1)
        go.wait(10)
        return GOOD

    llm._other = slow

    def ask(i):
        try:
            return llm.ask("", f"{i}" * 1_000_000, SCHEMA)  # costs 0.20 at least
        except Unavailable:
            refused.append(1)
            if len(refused) == 3:
                go.set()
            return None

    with ThreadPoolExecutor(5) as pool:
        got = list(pool.map(ask, range(5)))
    assert len(started) == 2 and got.count(None) == 3 and llm._running == pytest.approx(0)


def test_limits_that_cannot_work_are_refused(monkeypatch, agent, server):  # noqa: F811
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    agent("")
    for backend, model in (("openai", "m"), ("codex", None), ("codex", "m"), ("kimi-code", None)):
        with pytest.raises(LLMError, match="--price"):
            LLM(backend, model, max_cost=1)
        LLM(backend, model, max_cost=1, price=Price(1, 2))
    with pytest.raises(LLMError, match="--price"):
        LLM("openai-compatible", "m", None, server["url"], max_cost=1)
    with pytest.raises(LLMError, match="--price"):
        LLM("ollama", "big:cloud", max_cost=1)
    for backend, model in (("codex", "gpt-6-luna"), ("ollama", "m"), ("gemini-cli", None), ("opencode", None)):
        LLM(backend, model, max_cost=1)


GPT = PRICES["gpt-6.2-sol"]


@pytest.mark.parametrize(
    "backend, model, told, cost, tokens",
    [
        (
            "codex",
            "gpt-6.2-sol",
            {"type": "turn.completed", "usage": {"input_tokens": 900, "cached_input_tokens": 400, "output_tokens": 50}},
            GPT.of(Usage(900, 50, 400)),
            [900, 50],
        ),
        (
            "antigravity",
            "gemini-4-neon",
            None,
            PRICES["gemini-4-neon"].of(Usage(900, 50, 400)),
            [900, 50],
        ),
        (
            "opencode",
            "x/y",
            {
                "type": "step_finish",
                "part": {
                    "cost": 0.25,
                    "tokens": {"input": 500, "output": 30, "reasoning": 20, "cache": {"read": 300, "write": 100}},
                },
            },
            0.25,
            [900, 50],
        ),
        (
            "opencode",
            "openai/gpt-6.2-sol",  # with a subscription
            {"type": "step_finish", "part": {"cost": 0, "tokens": {"input": 900, "output": 50}}},
            GPT.of(Usage(900, 50, 0, 0)),
            [900, 50],
        ),
        ("opencode", "a/b-free", {"type": "step_finish", "part": {"cost": 0, "tokens": {"input": 9}}}, 0, [9, 0]),
    ],
)
def test_cost_of_agents(agent, backend, model, told, cost, tokens):  # noqa: F811
    out = ANSWERS[backend] + "\n" + lines(told) if told else ANSWERS[backend]
    if backend == "antigravity":
        usage = {"input_tokens": 900, "output_tokens": 50, "thinking_tokens": 40, "cache_read_tokens": 400}
        result = {"status": "SUCCESS", "structured_output": GOOD, "usage": usage}
        out = lines({"event": "result", "result": result})
    agent(out, out_file=TEXT)
    llm = LLM(backend, model, max_cost=1)
    assert llm.ask("s", "p", SCHEMA, stage="read") == GOOD
    assert llm.cost == pytest.approx(cost) and llm.tokens == tokens and not llm.estimated


def test_cost_of_agents_with_one_answer(agent):  # noqa: F811
    tokens = {"input": 500, "prompt": 900, "candidates": 30, "total": 950, "cached": 400, "thoughts": 20, "tool": 0}
    both = {"gemini-4-neon": {"tokens": tokens}, "gemini-3.5-flash-lite": {"tokens": tokens}}
    agent(json.dumps({"response": TEXT, "stats": {"models": both}}))
    llm = LLM("gemini-cli", max_cost=1)
    llm.ask("s", "p", SCHEMA)
    used = Usage(900, 50, 400)
    expected = PRICES["gemini-4-neon"].of(used) + PRICES["gemini-3.5-flash-lite"].of(used)
    assert llm.cost == pytest.approx(expected) and llm.tokens == [1800, 100]

    usage = {"input_tokens": 500, "cache_read_input_tokens": 400, "cache_creation_input_tokens": 0, "output_tokens": 50}
    agent(json.dumps({"text": TEXT, "usage": usage}))
    llm = LLM("grok-build", "grok-4.7")
    llm.ask("s", "p", SCHEMA)
    assert llm.cost == pytest.approx(PRICES["grok-4.7"].of(Usage(900, 50, 400, 0)))
    agent(json.dumps({"text": TEXT, "usage": usage, "total_cost_usd": 0.5}))
    llm = LLM("grok-build")
    llm.ask("s", "p", SCHEMA)
    assert llm.cost == 0.5

    agent(
        json.dumps({"ok": True, "outputs": [{"text": TEXT}], "usage": {"input": 500, "cacheRead": 400, "output": 50}})
    )
    llm = LLM("openclaw", "openai/gpt-6.2-sol")
    llm.ask("s", "p", SCHEMA)
    assert llm.cost == pytest.approx(GPT.of(Usage(900, 50, 400))) and not llm.estimated


@pytest.mark.parametrize("backend", list(agents.AGENTS))
def test_agents_that_do_not_tell_their_tokens_are_estimated(agent, backend):  # noqa: F811
    agent(ANSWERS[backend], out_file=TEXT)
    llm = LLM(backend, "gpt-6.2-sol", max_cost=1)
    llm.ask("s", "p" * 9999, SCHEMA)
    assert llm.estimated and 0.05 < llm.cost < 0.5 and llm.tokens == [0, 0]


def test_a_limit_ends_when_the_price_turns_out_to_be_unknown(agent, tmp_path):  # noqa: F811
    tokens = {"prompt": 900, "candidates": 30}
    agent(json.dumps({"response": TEXT, "stats": {"models": {"gemini-9": {"tokens": tokens}}}}))
    llm = LLM("gemini-cli", cache=tmp_path, max_cost=1)
    assert llm.ask("s", "p", SCHEMA) == GOOD  # it is paid, so it is kept
    with pytest.raises(Unavailable, match="price of gemini-9 is not known"):
        llm.ask("s", "other", SCHEMA)
    llm = LLM("gemini-cli", cache=tmp_path)
    assert [llm.ask("s", x, SCHEMA) for x in "ab"] == [GOOD] * 2  # no limit, no problem


def test_why_codex_failed(agent):  # noqa: F811
    agent(lines({"type": "turn.failed", "error": {"message": "You've hit your usage limit"}}), 1)
    with pytest.raises(Unavailable, match=r"^You've hit"):
        LLM("codex").ask("s", "p", SCHEMA)
