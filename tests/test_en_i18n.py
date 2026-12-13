# -*- coding: utf-8 -*-
"""Verify English prescreen rules, fact aliases, stopwords, and historical retrieval."""
from __future__ import annotations

from hippo.core.store import fact_keys
from hippo.core.keywords import clean_keywords
from hippo.core.prescreen import load_rules, prescreen
from hippo.core.retrieve import HISTORICAL, RECENT, parse_query


def test_english_prescreen_passes_signals_and_blocks_questions():
    rules = load_rules()
    assert prescreen("I live in Singapore and work at Acme.", rules=rules).passed
    assert prescreen("I'm allergic to peanuts.", rules=rules).passed
    assert prescreen("I prefer Rust over Go for backend systems.", rules=rules).passed
    assert prescreen("Remind me tomorrow at 9am to deploy Postgres.", rules=rules).passed
    assert prescreen("Remember that my homelab runs Proxmox.", rules=rules).passed
    assert not prescreen("Where do I live?", rules=rules).passed
    assert not prescreen("ok", rules=rules).passed


def test_english_fact_key_aliases_resolve():
    fk = fact_keys()
    assert fk.canonical("city") == "city"
    assert fk.canonical("residence") == "city"
    assert fk.canonical("employer") == "employer"
    assert fk.canonical("company") == "employer"
    assert fk.canonical("allergies") == "allergy"
    assert fk.canonical("hobbies") == "hobby"
    assert fk.canonical("university") == "school"


def test_english_stopwords_filtered_and_long_words_kept():
    kws = clean_keywords(["the", "and", "architecture", "internationalization", "PostgreSQL", "what"])
    assert "the" not in kws
    assert "and" not in kws
    assert "what" not in kws
    assert "architecture" in kws
    assert "internationalization" in kws
    assert "PostgreSQL" in kws


def test_english_historical_recent_and_case_insensitive_entity(store):
    eid = store.upsert_entity(session="s1", canonical="Alex", type="person", aliases=["Al"])
    q_hist = parse_query("Remember when alex lived in Seattle previously?", "s1", store)
    assert q_hist.mode == HISTORICAL
    assert eid in q_hist.entity_ids

    q_recent = parse_query("What did we discuss recently?", "s1", store)
    assert q_recent.mode == RECENT

    # Word boundary guard: "Al" must not falsely match "always"
    q_nobound = parse_query("I always drink coffee in the morning", "s1", store)
    assert eid not in q_nobound.entity_ids


def test_fts5_bm25_idf_fusion_ranks_rare_topic_above_common_entity(store):
    from hippo.core.rank import l2_search

    alex_id = store.upsert_entity(session="s2", canonical="Alex", type="person")
    now = 1_700_000_000
    # 5 generic Alex turns mentioning "meeting"
    for i in range(5):
        eid = store.add_event(
            session="s2",
            raw=f"Alex: Had a quick meeting about sprint {i}.",
            summary=f"Alex: Had a quick meeting about sprint {i}.",
            keywords=["alex", "meeting", "sprint"],
            event_time=now + i * 60,
            w0=0.6,
            weight=0.6,
        )
        store.conn.execute(
            "INSERT OR IGNORE INTO event_entities(event_id, entity_id) VALUES (?, ?)",
            (eid, alex_id),
        )
    # 1 older turn mentioning a rare topic only in summary (not in keywords)
    target_id = store.add_event(
        session="s2",
        raw="Alex: I finally fixed the Kubernetes etcd snapshot corruption bug.",
        summary="Alex: I finally fixed the Kubernetes etcd snapshot corruption bug.",
        keywords=["alex", "fixed"],
        event_time=now - 3600,
        w0=0.6,
        weight=0.6,
    )
    store.conn.execute(
        "INSERT OR IGNORE INTO event_entities(event_id, entity_id) VALUES (?, ?)",
        (target_id, alex_id),
    )
    store.conn.commit()

    res = l2_search(store, "s2", "What did Alex fix about Kubernetes etcd corruption?", limit=3)
    assert res.items
    assert res.items[0].id == target_id

