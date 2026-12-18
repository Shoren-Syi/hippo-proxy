"""MCP tool schema definitions for hippo-proxy."""

from __future__ import annotations

from typing import Any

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
