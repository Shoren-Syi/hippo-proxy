# -*- coding: utf-8 -*-
"""Tests for the zero-dependency MCP stdio server (`hippo mcp`)."""
from __future__ import annotations

import io
import json

from hippo.adapters.mcp import HippoMCPServer
from hippo.config import Config


def _rpc(server: HippoMCPServer, method: str, params: dict | None = None, req_id: int = 1):
    req = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        req["params"] = params
    return server.handle(req)


def test_mcp_initialize_and_tools_list(tmp_path):
    srv = HippoMCPServer(tmp_path / "mem.db", Config())
    init = _rpc(srv, "initialize", {"protocolVersion": "2025-03-26"})
    assert init["result"]["protocolVersion"] == "2025-03-26"
    assert init["result"]["serverInfo"]["name"] == "hippo-proxy"
    assert srv.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

    tools = _rpc(srv, "tools/list")["result"]["tools"]
    names = {t["name"] for t in tools}
    assert {"hippo_remember", "hippo_recall", "hippo_set_fact", "hippo_facts",
            "hippo_traits", "hippo_pin", "hippo_stats"} <= names


def test_mcp_remember_recall_facts_pin_stats_and_resources(tmp_path):
    srv = HippoMCPServer(tmp_path / "mem.db", Config())

    # 1) Remember & pin
    r1 = _rpc(srv, "tools/call", {
        "name": "hippo_remember",
        "arguments": {
            "text": "Our production Postgres cutover is scheduled for Sunday 02:00 UTC.",
            "keywords": ["Postgres", "cutover", "Sunday"],
            "pin": True,
            "session": "work",
        },
    })
    assert r1["result"]["isError"] is False
    data1 = json.loads(r1["result"]["content"][0]["text"])
    assert data1["ok"] is True
    eid = data1["event_id"]

    # 2) Set fact (with alias resolution) & supersede
    r2 = _rpc(srv, "tools/call", {
        "name": "hippo_set_fact",
        "arguments": {"key": "residence", "value": "Tokyo", "session": "work"},
    })
    f1 = json.loads(r2["result"]["content"][0]["text"])
    assert f1["key"] == "city" and f1["value"] == "Tokyo"

    r3 = _rpc(srv, "tools/call", {
        "name": "hippo_set_fact",
        "arguments": {"key": "city", "value": "Singapore", "session": "work"},
    })
    f2 = json.loads(r3["result"]["content"][0]["text"])
    assert f2["key"] == "city" and f2["value"] == "Singapore"

    # 3) Active facts should only show Singapore (0 contradictions)
    rf = _rpc(srv, "tools/call", {"name": "hippo_facts", "arguments": {"session": "work"}})
    facts_data = json.loads(rf["result"]["content"][0]["text"])
    active_cities = [f["value"] for f in facts_data["facts"] if f["key"] == "city" and f["active"]]
    assert active_cities == ["Singapore"]

    # 4) Recall with packed context
    rr = _rpc(srv, "tools/call", {
        "name": "hippo_recall",
        "arguments": {"query": "When is the Postgres cutover?", "session": "work", "include_pack": True},
    })
    rec = json.loads(rr["result"]["content"][0]["text"])
    assert any("Postgres" in e["summary"] for e in rec["events"])
    assert "Postgres" in rec["packed_context"]

    # 5) Pin list & unpin
    rp = _rpc(srv, "tools/call", {"name": "hippo_pin", "arguments": {"session": "work"}})
    assert any(item["id"] == eid for item in json.loads(rp["result"]["content"][0]["text"])["pinned"])
    ru = _rpc(srv, "tools/call", {"name": "hippo_pin", "arguments": {"event_id": eid, "unpin": True}})
    assert json.loads(ru["result"]["content"][0]["text"])["pinned"] is False

    # 6) Stats & Resources
    rs = _rpc(srv, "tools/call", {"name": "hippo_stats", "arguments": {}})
    st = json.loads(rs["result"]["content"][0]["text"])
    assert st["counts"]["events"] >= 1

    res_list = _rpc(srv, "resources/list")["result"]["resources"]
    assert any(r["uri"] == "hippo://stats" for r in res_list)
    res_read = _rpc(srv, "resources/read", {"uri": "hippo://stats"})
    assert json.loads(res_read["result"]["contents"][0]["text"])["ok"] is True


def test_mcp_stdio_roundtrip(tmp_path):
    srv = HippoMCPServer(tmp_path / "mem.db", Config())
    inp = io.StringIO(
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}) + "\n"
        + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "hippo_stats", "arguments": {}}}) + "\n"
    )
    out = io.StringIO()
    assert srv.serve_stdio(stdin=inp, stdout=out) == 0
    lines = [json.loads(x) for x in out.getvalue().splitlines() if x.strip()]
    assert len(lines) == 2
    assert lines[0]["id"] == 1 and lines[0]["result"] == {}
    assert lines[1]["id"] == 2 and lines[1]["result"]["isError"] is False
