import io
import json

from flowcast.agent import FlowCastAgent, MockPlanner, make_backend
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
        ("optimize_network", {"day": "peak", "flex_capacity": 50}),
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
    result = FlowCastAgent(session).run("Where should flexible capacity go?")
    tools_used = [t["tool"] for t in result.trace]
    assert result.backend == "mock"
    assert tools_used[:2] == ["network_summary", "forecast_volume"]
    assert "optimize_network" in tools_used and "search_playbook" in tools_used
    assert "Peak plan" in result.answer and "synthetic" in result.answer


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
