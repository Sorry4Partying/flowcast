import io
import json

import pytest

from flowcast.agent import FlowCastAgent, MockPlanner, Reply, make_backend, parse_intent
from flowcast.mcp_server import MCPServer
from flowcast.rag import KnowledgeBase
from flowcast.tools import build_tools, call_tool, mcp_tool_specs, openai_tool_specs


def test_tool_specs_are_valid(session):
    tools = build_tools(session)
    names = {t["function"]["name"] for t in openai_tool_specs(tools)}
    assert {"network_summary", "forecast_volume", "optimize_network", "what_if_capacity", "search_playbook"} <= names
    for spec in mcp_tool_specs(tools):
        assert spec["inputSchema"]["type"] == "object"


def test_tools_return_json(session):
    tools = build_tools(session)
    for name, args in [
        ("network_summary", {}),
        ("forecast_volume", {"horizon_days": 7}),
        ("optimize_network", {"day": "peak", "flex_capacity": 50_000}),
        ("optimize_network", {"day": "peak", "weather_hub": "MEM", "sort_capacity_pct": 60}),
        ("search_playbook", {"query": "surge buffer"}),
    ]:
        out = call_tool(tools, name, args)
        assert "error" not in out, out
        json.dumps(out)


def test_tool_errors_are_data(session):
    tools = build_tools(session)
    assert "error" in call_tool(tools, "nope", {})
    assert "error" in call_tool(tools, "what_if_capacity", {"arc": "bad", "delta": 1})


def test_rag_ranks_relevant_section():
    hits = KnowledgeBase().search("seasonal naive benchmark WAPE", k=1)
    assert hits and hits[0][1].doc == "forecast-quality"


def test_backend_defaults_to_mock():
    assert isinstance(make_backend(), MockPlanner)


def test_agent_loop_offline(session):
    result = FlowCastAgent(session).run("Plan next week and tell me where flexible capacity should go.")
    tools_used = [t["tool"] for t in result.trace]
    assert result.backend == "mock"
    assert tools_used[0] == "forecast_volume"
    assert tools_used.count("optimize_network") == 2  # base plan + flex plan
    assert "search_playbook" in tools_used
    assert "Peak plan" in result.answer and "M pieces" in result.answer


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("add 50,000 pieces on SDF->SEA", ("SDF->SEA", 50000.0)),
        ("what if ORD -> SDF loses 30k?", ("ORD->SDF", -30000.0)),
        ("cut CVG->IND:ground by 10,000", ("CVG->IND:ground", -10000.0)),
        ("add 1.2 million on MEM->LAX", ("MEM->LAX", 1200000.0)),
    ],
)
def test_parse_intent_what_if(question, expected):
    assert parse_intent(question).what_if == expected


def test_parse_intent_multiplier_and_flex():
    assert parse_intent("demand 20% hot").multiplier == pytest.approx(1.2)
    assert parse_intent("stress at 1.75x").multiplier == pytest.approx(1.75)
    assert parse_intent("we have 300k pieces of flex lift").flex == 300000
    assert parse_intent("MEM sort at 70% because of weather").weather == ("MEM", 70.0)
    assert parse_intent("storm at SDF, sort down 25%").weather == ("SDF", 75.0)
    assert parse_intent("what does the playbook say about surges?").multiplier is None
    open_q = parse_intent("hello")
    assert open_q.summary and open_q.forecast and open_q.plan


def test_mcp_round_trip(session):
    server = MCPServer(session)
    reqs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "network_summary", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 4, "method": "bogus"},
    ]
    out = io.StringIO()
    server.serve(io.StringIO("\n".join(json.dumps(r) for r in reqs) + "\n"), out)
    resps = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [r["id"] for r in resps] == [1, 2, 3, 4]
    assert resps[0]["result"]["serverInfo"]["name"] == "flowcast"
    assert len(resps[1]["result"]["tools"]) == 5
    assert json.loads(resps[2]["result"]["content"][0]["text"])["data"] == "synthetic"
    assert resps[3]["error"]["code"] == -32601


def test_xai_backend_parses_tool_calls(monkeypatch):
    """Exercise the real xAI backend against a stubbed OpenAI client (no network)."""
    from types import SimpleNamespace as NS

    from flowcast import agent as agent_mod

    captured = {}

    def create(**kwargs):
        captured.update(kwargs)
        call = NS(id="c1", function=NS(name="forecast_volume", arguments='{"horizon_days": 5}'))
        return NS(choices=[NS(message=NS(content=None, tool_calls=[call]))])

    backend = agent_mod.XAIBackend(api_key="test-key", model="grok-test")
    monkeypatch.setattr(backend, "client", NS(chat=NS(completions=NS(create=create))))
    reply = backend.chat([{"role": "user", "content": "hi"}], [])
    assert captured["model"] == "grok-test" and captured["tool_choice"] == "auto"
    assert reply.tool_calls[0].name == "forecast_volume"
    assert reply.tool_calls[0].arguments == {"horizon_days": 5}
    assert str(agent_mod.XAIBackend("k").client.base_url).startswith("https://api.x.ai/v1")


def test_eval_suite_passes_offline():
    from flowcast.evaluation import run_suite

    results = run_suite()
    failed = [r for r in results if not r.passed]
    assert len(results) >= 20 and not failed, failed


def test_eval_suite_catches_a_bad_agent(session):
    """The harness must fail an agent that answers without calling tools."""
    from flowcast.evaluation import AGENT_CASES, run_agent_case

    class Lazy:
        name = "lazy"

        def chat(self, messages, tools):
            return Reply("Looks fine to me.", [])

    results = [run_agent_case(c, session, Lazy()) for c in AGENT_CASES]
    assert not any(r.passed for r in results)
