"""Zero-dependency Model Context Protocol (MCP) stdio server for hippo-proxy.

Run directly via CLI:
    hippo mcp
    hippo mcp --dir ~/.hippo --session main

Exposes Hippo's SQLite WAL memory engine (events, temporal facts, entity cards,
Ebbinghaus forgetting curve, pinning, deep archive recall) to Claude Code,
Cursor, Codex, Windsurf, Antigravity, and Claude Desktop over JSON-RPC 2.0 stdio.
"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

from .. import __version__
from ..config import Config, load_config
from ..core import migrate as mig
from ..core.card import render_card
from ..core.db import connect
from ..core.drill import drill, format_event
from ..core.keywords import clean_keywords
from ..core.pack import pack
from ..core.rank import l2_search
from ..core.retrieve import parse_query
from ..core.store import Store, fact_keys
from ..core.timeparse import parse_when

SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")

TOOLS: list[dict[str, Any]] = [
    {
        "name": "hippo_remember",
        "description": (
            "Store a durable episodic memory, decision, lesson, or preference in Hippo's "
            "local SQLite store. Set pin=true for critical rules/facts that must never decay."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Verbatim fact, decision, or event to remember."},
                "summary": {"type": "string", "description": "Optional concise summary (defaults to text)."},
                "keywords": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional search keywords (auto-extracted if omitted).",
                },
                "session": {"type": "string", "description": "Session/workspace namespace (default: server default)."},
                "kind": {"type": "string", "description": "Memory kind (default: event)."},
                "pin": {"type": "boolean", "description": "If true, pin permanently so it never decays."},
            },
            "required": ["text"],
        },
    },
    {
        "name": "hippo_recall",
        "description": (
            "Search Hippo's 3-stage SQLite memory (L1 entity/time/FTS5 -> L2 Ebbinghaus rank -> "
            "L3 verbatim drill) and optionally return the prefix-packed memory block."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Natural language query or topic to recall."},
                "session": {"type": "string", "description": "Session/workspace namespace."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 30, "description": "Max events (default 8)."},
                "include_pack": {"type": "boolean", "description": "Include full assembled context block (default false)."},
                "deep": {"type": "boolean", "description": "Also search yearly cold archive DBs (default false)."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "hippo_set_fact",
        "description": (
            "Record or update a canonical temporal fact (e.g. city, employer, occupation, allergy, "
            "diet, hobby, goal). Single-valued facts automatically supersede old values with timestamps."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "key": {"type": "string", "description": "Canonical fact key or alias (e.g. city, employer, allergy, hobby)."},
                "value": {"type": "string", "description": "Fact value."},
                "entity": {"type": "string", "description": "Optional entity/person name (defaults to user)."},
                "session": {"type": "string", "description": "Session/workspace namespace."},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1, "description": "Confidence score (default 0.85)."},
            },
            "required": ["key", "value"],
        },
    },
    {
        "name": "hippo_facts",
        "description": (
            "List active temporal facts, or query a historical point-in-time fact value using `at`."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": {"type": "string", "description": "Session/workspace namespace."},
                "key": {"type": "string", "description": "Optional fact key (required when using `at`)."},
                "at": {"type": "string", "description": "Optional date/time (e.g. '2026-03-01') for point-in-time lookup."},
                "include_historical": {"type": "boolean", "description": "Include superseded historical facts."},
            },
        },
    },
    {
        "name": "hippo_traits",
        "description": "Inspect evidence-backed entity trait cards, or list all tracked entities.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": {"type": "string", "description": "Session/workspace namespace."},
                "entity": {"type": "string", "description": "Optional entity name or alias to inspect."},
            },
        },
    },
    {
        "name": "hippo_pin",
        "description": "Pin or unpin an event by ID so it never decays, or list all pinned memories.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "event_id": {"type": "integer", "description": "Event ID to pin/unpin (omit to list pinned events)."},
                "unpin": {"type": "boolean", "description": "If true, unpin the specified event_id."},
                "session": {"type": "string", "description": "Session/workspace namespace."},
            },
        },
    },
    {
        "name": "hippo_stats",
        "description": "Return Hippo memory counts, hot/warm/cold tier distribution, and SQLite DB size.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": {"type": "string", "description": "Optional session filter."},
            },
        },
    },
]


class HippoMCPServer:
    """Stateless-per-call MCP JSON-RPC 2.0 handler backed by Hippo's SQLite WAL store."""

    def __init__(self, db_path: Path, cfg: Config, *, default_session: str = "main") -> None:
        self.db_path = Path(db_path).expanduser()
        self.cfg = cfg
        self.default_session = default_session or cfg.session.default or "main"
        self._ensure_db()

    def _ensure_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = connect(self.db_path)
        try:
            mig.migrate(conn)
        finally:
            conn.close()

    def _open(self) -> Store:
        return Store.open(self.db_path, self.cfg)

    def _session(self, args: dict[str, Any]) -> str:
        s = str(args.get("session") or "").strip()
        return s or self.default_session

    # ------------------------------------------------------------ JSON-RPC dispatch
    def handle(self, req: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(req, dict):
            return self._error(None, -32600, "Invalid Request")
        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params") or {}

        # Notifications have no `id` and expect no reply
        if req_id is None and isinstance(method, str) and method.startswith("notifications/"):
            return None

        if not isinstance(method, str):
            return self._error(req_id, -32600, "Missing method")

        try:
            if method == "initialize":
                client_ver = str(params.get("protocolVersion") or "")
                ver = client_ver if client_ver in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[0]
                return self._ok(req_id, {
                    "protocolVersion": ver,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                    },
                    "serverInfo": {"name": "hippo-proxy", "version": __version__},
                })
            if method == "ping":
                return self._ok(req_id, {})
            if method == "tools/list":
                return self._ok(req_id, {"tools": TOOLS})
            if method == "tools/call":
                name = str(params.get("name") or "")
                arguments = params.get("arguments") or {}
                if not isinstance(arguments, dict):
                    return self._error(req_id, -32602, "Tool arguments must be an object")
                return self._ok(req_id, self._call_tool(name, arguments))
            if method == "resources/list":
                return self._ok(req_id, {
                    "resources": [
                        {
                            "uri": "hippo://stats",
                            "name": "Hippo Memory Stats",
                            "description": "Live counts, tier distribution, and SQLite DB size.",
                            "mimeType": "application/json",
                        },
                        {
                            "uri": f"hippo://facts/{self.default_session}",
                            "name": f"Active Facts ({self.default_session})",
                            "description": "Current active temporal facts for the default session.",
                            "mimeType": "application/json",
                        },
                    ]
                })
            if method == "resources/read":
                uri = str(params.get("uri") or "")
                return self._ok(req_id, self._read_resource(uri))
            return self._error(req_id, -32601, f"Method not found: {method}")
        except Exception as exc:  # noqa: BLE001
            return self._error(req_id, -32603, f"Internal error: {exc}")

    # ------------------------------------------------------------ tool handlers
    def _call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        dispatch = {
            "hippo_remember": self._tool_remember,
            "hippo_recall": self._tool_recall,
            "hippo_set_fact": self._tool_set_fact,
            "hippo_facts": self._tool_facts,
            "hippo_traits": self._tool_traits,
            "hippo_pin": self._tool_pin,
            "hippo_stats": self._tool_stats,
        }
        fn = dispatch.get(name)
        if fn is None:
            return self._tool_result(f"Unknown tool: {name}", is_error=True)
        try:
            text = fn(args)
            return self._tool_result(text, is_error=False)
        except ValueError as exc:
            return self._tool_result(str(exc), is_error=True)

    def _tool_remember(self, args: dict[str, Any]) -> str:
        text = str(args.get("text") or "").strip()
        if not text:
            raise ValueError("`text` is required and cannot be empty.")
        session = self._session(args)
        summary = str(args.get("summary") or "").strip() or text[:120]
        raw_kw = args.get("keywords")
        if isinstance(raw_kw, list) and raw_kw:
            kws = clean_keywords([str(k) for k in raw_kw])
        else:
            kws = clean_keywords(text) or text.split()[:6]
        kind = str(args.get("kind") or "event").strip() or "event"
        pinned = 1 if args.get("pin") else 0

        with self._open() as store:
            eid = store.add_event(
                session=session,
                raw=text,
                summary=summary,
                keywords=kws,
                kind=kind,
                pinned=pinned,
                w0=0.9 if pinned else 0.65,
            )
        return json.dumps({
            "ok": True,
            "event_id": eid,
            "session": session,
            "pinned": bool(pinned),
            "keywords": kws,
            "summary": summary,
        }, ensure_ascii=False)

    def _tool_recall(self, args: dict[str, Any]) -> str:
        query = str(args.get("query") or "").strip()
        if not query:
            raise ValueError("`query` is required.")
        session = self._session(args)
        limit = max(1, min(30, int(args.get("limit") or 8)))
        include_pack = bool(args.get("include_pack"))
        deep = bool(args.get("deep"))

        with self._open() as store:
            q = parse_query(query, session, store, tz=self.cfg.timezone)
            res = l2_search(store, session, query, query=q, limit=limit)
            dr = drill(store, res, text=query, tz=self.cfg.timezone)
            events_out = []
            for it in res.items:
                e = it.event
                events_out.append({
                    "id": e.id,
                    "score": round(float(it.score), 4),
                    "tier": e.tier,
                    "weight": round(float(e.weight), 3),
                    "pinned": bool(e.pinned),
                    "summary": e.summary,
                    "keywords": e.keywords,
                    "formatted": format_event(e, it.depth, body=it.raw_text or None),
                })

            facts_out = [
                {"key": f.key, "value": f.value, "entity": who or "user", "active": f.valid_to is None}
                for f, who in store.list_facts(session)
            ]

            payload: dict[str, Any] = {
                "ok": True,
                "session": session,
                "mode": q.mode,
                "entities": q.entity_names,
                "events": events_out,
                "active_facts": facts_out,
            }
            if deep:
                payload["archive_hits"] = store.search_archive(query, limit=5)
            if include_pack:
                pres = pack(store, session, query, cfg=self.cfg, use_cache=False)
                payload["packed_context"] = pres.text
                payload["packed_tokens"] = pres.total_tokens
            if dr.drilled:
                payload["drilled_ids"] = [it.id for it in dr.drilled]
        return json.dumps(payload, ensure_ascii=False, indent=2)

    def _tool_set_fact(self, args: dict[str, Any]) -> str:
        raw_key = str(args.get("key") or "").strip()
        value = str(args.get("value") or "").strip()
        if not raw_key or not value:
            raise ValueError("Both `key` and `value` are required.")
        session = self._session(args)
        fk = fact_keys()
        canon_key = fk.canonical(raw_key)
        if not canon_key:
            valid = sorted(fk.keys.keys())
            raise ValueError(f"Unknown fact key '{raw_key}'. Allowed keys: {', '.join(valid)}")
        entity_name = str(args.get("entity") or "").strip()
        conf = float(args.get("confidence") if args.get("confidence") is not None else 0.85)

        with self._open() as store:
            eid = None
            if entity_name:
                eid = store.upsert_entity(session=session, canonical=entity_name, type="person", confidence=conf)
            fw = store.set_fact(
                session=session,
                key=canon_key,
                value=value,
                entity_id=eid,
                confidence=conf,
                when=int(time.time()),
            )
        return json.dumps({
            "ok": True,
            "fact_id": fw.id,
            "key": canon_key,
            "value": value,
            "action": fw.action,
            "reason": getattr(fw, "why", "") or getattr(fw, "reason", ""),
            "session": session,
        }, ensure_ascii=False)

    def _tool_facts(self, args: dict[str, Any]) -> str:
        session = self._session(args)
        key = str(args.get("key") or "").strip()
        at = str(args.get("at") or "").strip()
        include_hist = bool(args.get("include_historical"))

        with self._open() as store:
            if at:
                if not key:
                    raise ValueError("`key` is required when querying with `at`.")
                canon_key = fact_keys().canonical(key) or key
                p = parse_when(at, tz=self.cfg.timezone)
                if p is None:
                    raise ValueError(f"Could not parse date/time '{at}'. Try 'YYYY-MM-DD'.")
                f = store.fact_as_of(session, canon_key, p.ts)
                if f is None:
                    return json.dumps({"ok": True, "found": False, "key": canon_key, "at": at}, ensure_ascii=False)
                return json.dumps({
                    "ok": True,
                    "found": True,
                    "key": f.key,
                    "value": f.value,
                    "valid_from": datetime.fromtimestamp(f.valid_from).strftime("%Y-%m-%d") if f.valid_from else None,
                    "valid_to": datetime.fromtimestamp(f.valid_to).strftime("%Y-%m-%d") if f.valid_to else None,
                }, ensure_ascii=False)

            rows = store.list_facts(session, include_historical=include_hist)
            canon_filter = (fact_keys().canonical(key) or key) if key else ""
            out = []
            for f, who in rows:
                if canon_filter and f.key != canon_filter:
                    continue
                out.append({
                    "key": f.key,
                    "value": f.value,
                    "entity": who or "user",
                    "confidence": round(float(f.confidence), 2),
                    "active": f.valid_to is None,
                })
        return json.dumps({"ok": True, "session": session, "facts": out}, ensure_ascii=False, indent=2)

    def _tool_traits(self, args: dict[str, Any]) -> str:
        session = self._session(args)
        entity_name = str(args.get("entity") or "").strip()
        with self._open() as store:
            if entity_name:
                ent = store.find_entity(session, entity_name)
                if ent is None:
                    return json.dumps({"ok": True, "found": False, "entity": entity_name}, ensure_ascii=False)
                traits = store.list_traits(ent.id, active_only=False)
                return json.dumps({
                    "ok": True,
                    "found": True,
                    "entity": ent.canonical,
                    "type": ent.type,
                    "aliases": list(ent.aliases),
                    "card": render_card(ent, traits),
                }, ensure_ascii=False, indent=2)
            ents = store.list_entities(session)
            items = [
                {
                    "id": e.id,
                    "canonical": e.canonical,
                    "type": e.type,
                    "aliases": list(e.aliases),
                    "traits_count": len(store.list_traits(e.id)),
                    "confidence": round(float(e.confidence), 2),
                }
                for e in ents
            ]
        return json.dumps({"ok": True, "session": session, "entities": items}, ensure_ascii=False, indent=2)

    def _tool_pin(self, args: dict[str, Any]) -> str:
        session = self._session(args)
        event_id = args.get("event_id")
        unpin = bool(args.get("unpin"))
        with self._open() as store:
            if event_id is not None:
                eid = int(event_id)
                ev = store.get_event(eid)
                if ev is None:
                    raise ValueError(f"Event #{eid} not found.")
                store.set_pinned(eid, not unpin)
                return json.dumps({
                    "ok": True,
                    "event_id": eid,
                    "pinned": not unpin,
                    "summary": ev.summary or ev.raw[:80],
                }, ensure_ascii=False)
            items = store.list_pinned(session)
            return json.dumps({
                "ok": True,
                "session": session,
                "pinned": [{"id": e.id, "summary": e.summary, "raw": e.raw[:120]} for e in items],
            }, ensure_ascii=False, indent=2)

    def _tool_stats(self, args: dict[str, Any]) -> str:
        with self._open() as store:
            counts = store.counts()
            tiers = store.tier_distribution()
            size_kb = round(self.db_path.stat().st_size / 1024, 1) if self.db_path.exists() else 0.0
        return json.dumps({
            "ok": True,
            "version": __version__,
            "db": str(self.db_path),
            "db_kb": size_kb,
            "counts": counts,
            "tiers": {"hot": tiers.get(1, 0), "warm": tiers.get(2, 0), "cold": tiers.get(3, 0)},
        }, ensure_ascii=False, indent=2)

    # ------------------------------------------------------------ resources
    def _read_resource(self, uri: str) -> dict[str, Any]:
        if uri == "hippo://stats":
            return {"contents": [{"uri": uri, "mimeType": "application/json", "text": self._tool_stats({})}]}
        if uri.startswith("hippo://facts/"):
            session = uri[len("hippo://facts/"):] or self.default_session
            return {"contents": [{"uri": uri, "mimeType": "application/json", "text": self._tool_facts({"session": session})}]}
        raise ValueError(f"Unknown resource URI: {uri}")

    # ------------------------------------------------------------ helpers
    @staticmethod
    def _tool_result(text: str, *, is_error: bool) -> dict[str, Any]:
        return {"content": [{"type": "text", "text": text}], "isError": is_error}

    @staticmethod
    def _ok(req_id: Any, result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    @staticmethod
    def _error(req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

    # ------------------------------------------------------------ stdio loop
    def serve_stdio(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> int:
        inp = stdin or sys.stdin
        out = stdout or sys.stdout
        for line in inp:
            raw = line.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError as exc:
                resp = self._error(None, -32700, f"Parse error: {exc}")
                out.write(json.dumps(resp, ensure_ascii=False) + "\n")
                out.flush()
                continue
            resp = self.handle(msg)
            if resp is not None:
                out.write(json.dumps(resp, ensure_ascii=False) + "\n")
                out.flush()
        return 0


def run_mcp(db_path: Path, cfg: Config, *, session: str = "main") -> int:
    server = HippoMCPServer(db_path, cfg, default_session=session)
    return server.serve_stdio()
