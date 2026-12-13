# -*- coding: utf-8 -*-
"""Public LoCoMo retrieval & compression benchmark for hippo-proxy.

Evaluates Hippo's zero-vector-DB SQLite WAL + FTS5 + kw_index retrieval pipeline
on the official Snap Research LoCoMo dataset (`locomo10.json`: 10 long multi-session
conversations, 5,882 turns, 1,540 answerable QA pairs across Single-Hop, Temporal,
Open-Domain, and Multi-Hop categories).

Usage:
    python -m hippo.tools.eval_locomo --dataset /path/to/locomo10.json
    python -m hippo.tools.eval_locomo --download --json /tmp/locomo.json

Metrics reported (100% deterministic, zero LLM calls, zero cherry-picking):
  - Evidence Turn Recall@K (Any-Hit): >=1 ground-truth evidence turn in top-K
  - Evidence Session Recall@K: ground-truth session represented in top-K
  - Token Reduction vs Full Replay: avg top-K retrieved tokens / full conversation tokens
  - Latency: p50 / p95 retrieval latency in milliseconds (SQLite on-disk or in-memory)

Note: This evaluates the retrieval & compression layer (context reachability upper
bound), not end-to-end LLM-as-a-Judge QA generation accuracy.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from hippo.config import load_config
from hippo.core.db import connect
from hippo.core.keywords import clean_keywords
from hippo.core.migrate import migrate
from hippo.core.rank import l2_search
from hippo.core.store import Store
from hippo.core.turns import estimate_tokens

LOCOMO_URL = "https://raw.githubusercontent.com/snap-research/locomo/main/data/locomo10.json"
CATEGORY_NAMES = {
    1: "Single-Hop",
    2: "Temporal",
    3: "Open-Domain",
    4: "Multi-Hop",
    5: "Adversarial",
}


def _parse_session_dt(text: str, fallback: int) -> int:
    """Parse LoCoMo date strings like '1:56 pm on 8 May, 2023' into Unix timestamps."""
    s = (text or "").strip()
    m = re.search(r"(\d{1,2})\s+([A-Za-z]+),?\s+(\d{4})", s)
    if m:
        day, mon, yr = m.group(1), m.group(2), m.group(3)
        for fmt in ("%d %B %Y", "%d %b %Y"):
            try:
                return int(datetime.strptime(f"{day} {mon} {yr}", fmt).timestamp())
            except ValueError:
                continue
    return fallback


def _extract_keywords(text: str, speaker: str, date_str: str) -> list[str]:
    """Extract deterministic local keywords (zero LLM calls) for LoCoMo turn indexing."""
    # Pull clean tokens from turn text + speaker + date words (month/year)
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'_-]*", f"{speaker} {date_str} {text}")
    cleaned = clean_keywords(words, entities=[speaker], limit=16)
    return cleaned or [speaker.lower()]


def _session_of_dia(dia_id: str) -> str:
    # 'D1:3' -> 'D1'
    return dia_id.split(":", 1)[0].strip()


def evaluate_locomo(
    dataset_path: Path,
    *,
    ks: tuple[int, ...] = (5, 10, 20),
    max_convs: int = 0,
) -> dict[str, Any]:
    data = json.loads(dataset_path.read_text(encoding="utf-8"))
    if max_convs > 0:
        data = data[:max_convs]

    cfg = load_config()
    # Allow wide candidate pool & generous retrieval budget to measure pure K-recall cleanly
    cfg.retrieve.max_candidates = 1000
    cfg.retrieve.min_weight = 0.0
    cfg.pack.memory_tokens = 4000
    cfg.rank.memory_budget_ratio = 1.0
    cfg.rank.summary_max_tokens = 200

    max_k = max(ks)
    totals = {k: {"any_hit": 0, "all_hit": 0, "sess_hit": 0, "tokens": []} for k in ks}
    by_cat: dict[int, dict[str, Any]] = {}
    latencies_ms: list[float] = []
    full_conv_tokens: list[int] = []
    total_qas = 0
    total_turns = 0

    for conv_idx, item in enumerate(data):
        conv = item["conversation"]
        session_name = f"locomo-{conv_idx}"
        speaker_a = str(conv.get("speaker_a") or "SpeakerA")
        speaker_b = str(conv.get("speaker_b") or "SpeakerB")

        conn = connect(":memory:")
        migrate(conn)
        store = Store(conn)
        store.attach_config(cfg)

        ent_a = store.upsert_entity(session=session_name, canonical=speaker_a, type="person", confidence=0.95)
        ent_b = store.upsert_entity(session=session_name, canonical=speaker_b, type="person", confidence=0.95)
        ent_map = {speaker_a.lower(): ent_a, speaker_b.lower(): ent_b}

        # Collect ordered sessions: session_1, session_2, ...
        sess_nums = sorted(
            int(k.split("_")[1])
            for k in conv
            if re.fullmatch(r"session_\d+", k) and isinstance(conv[k], list)
        )

        event_to_dia: dict[int, str] = {}
        conv_full_text_parts: list[str] = []
        base_ts = int(datetime(2023, 1, 1).timestamp())

        for snum in sess_nums:
            date_str = str(conv.get(f"session_{snum}_date_time") or "")
            ts = _parse_session_dt(date_str, base_ts + snum * 86400 * 7)
            turns = conv[f"session_{snum}"]
            for tidx, turn in enumerate(turns):
                dia_id = str(turn.get("dia_id") or f"D{snum}:{tidx + 1}")
                speaker = str(turn.get("speaker") or "")
                text = str(turn.get("text") or "").strip()
                caption = str(turn.get("blip_caption") or "").strip()
                if caption:
                    text = f"{text} [Image: {caption}]" if text else f"[Image: {caption}]"
                if not text:
                    continue
                total_turns += 1
                raw_line = f"[{date_str}] {speaker}: {text}" if date_str else f"{speaker}: {text}"
                conv_full_text_parts.append(raw_line)
                kws = _extract_keywords(text, speaker, date_str)
                eid = store.add_event(
                    session=session_name,
                    raw=raw_line,
                    summary=raw_line,
                    keywords=kws,
                    event_time=ts + tidx * 60,
                    w0=0.6,
                    weight=0.6,
                    tier=2,
                )
                event_to_dia[eid] = dia_id
                sp_eid = ent_map.get(speaker.lower())
                linked_eids: set[int] = set()
                if sp_eid is not None:
                    linked_eids.add(sp_eid)
                for ename, ent_id in ent_map.items():
                    if re.search(rf"\b{re.escape(ename)}\b", text, re.IGNORECASE):
                        linked_eids.add(ent_id)
                if linked_eids:
                    store.link_entities(eid, linked_eids)
        conv_tokens = estimate_tokens("\n".join(conv_full_text_parts))
        full_conv_tokens.append(conv_tokens)

        # Evaluate Categories 1..4 (answerable questions with ground-truth evidence)
        for qa in item["qa"]:
            cat = int(qa.get("category", 0))
            if cat == 5:
                continue  # Adversarial unanswerable category has no factual evidence recall target
            evidence = [str(e).strip() for e in (qa.get("evidence") or []) if str(e).strip()]
            if not evidence:
                continue
            # Some LoCoMo evidence entries contain semicolon-separated dia_ids like "D1:3; D2:4"
            ev_ids: set[str] = set()
            for e in evidence:
                for part in re.split(r"[;,]\s*", e):
                    if part.strip():
                        ev_ids.add(part.strip())
            ev_sessions = {_session_of_dia(d) for d in ev_ids}

            question = str(qa["question"])
            t0 = time.perf_counter()
            res = l2_search(store, session_name, question, limit=max_k, use_raw=False)
            ms = (time.perf_counter() - t0) * 1000
            latencies_ms.append(ms)

            ranked_dias = [event_to_dia.get(it.id, "") for it in res.items]
            ranked_toks = [estimate_tokens(it.event.summary or "") for it in res.items]

            total_qas += 1
            cat_bucket = by_cat.setdefault(cat, {"n": 0, **{k: 0 for k in ks}})
            cat_bucket["n"] += 1

            for k in ks:
                top_dias = set(ranked_dias[:k])
                top_sessions = {_session_of_dia(d) for d in top_dias if d}
                any_hit = bool(top_dias & ev_ids)
                all_hit = ev_ids.issubset(top_dias)
                sess_hit = bool(top_sessions & ev_sessions)
                totals[k]["any_hit"] += int(any_hit)
                totals[k]["all_hit"] += int(all_hit)
                totals[k]["sess_hit"] += int(sess_hit)
                totals[k]["tokens"].append(sum(ranked_toks[:k]))
                cat_bucket[k] += int(any_hit)

        store.close()

    avg_full_tokens = statistics.mean(full_conv_tokens) if full_conv_tokens else 1.0
    lat_sorted = sorted(latencies_ms)
    p50 = statistics.median(lat_sorted) if lat_sorted else 0.0
    p95 = lat_sorted[min(len(lat_sorted) - 1, int(len(lat_sorted) * 0.95))] if lat_sorted else 0.0

    summary_by_k = {}
    for k in ks:
        avg_k_tok = statistics.mean(totals[k]["tokens"]) if totals[k]["tokens"] else 0.0
        summary_by_k[str(k)] = {
            "evidence_recall_any": round(totals[k]["any_hit"] / max(1, total_qas), 4),
            "evidence_recall_all": round(totals[k]["all_hit"] / max(1, total_qas), 4),
            "session_recall": round(totals[k]["sess_hit"] / max(1, total_qas), 4),
            "avg_tokens": round(avg_k_tok, 1),
            "token_ratio_vs_full": round(avg_k_tok / max(1.0, avg_full_tokens), 4),
            "token_savings_pct": round((1.0 - avg_k_tok / max(1.0, avg_full_tokens)) * 100, 1),
        }

    cat_summary = {}
    for cat, b in sorted(by_cat.items()):
        cat_summary[CATEGORY_NAMES.get(cat, str(cat))] = {
            "n": b["n"],
            **{f"recall@{k}": round(b[k] / max(1, b["n"]), 4) for k in ks},
        }

    return {
        "dataset": str(dataset_path.name),
        "conversations": len(data),
        "total_turns": total_turns,
        "total_qas": total_qas,
        "avg_full_conv_tokens": round(avg_full_tokens, 1),
        "latency_p50_ms": round(p50, 2),
        "latency_p95_ms": round(p95, 2),
        "by_k": summary_by_k,
        "by_category": cat_summary,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Evaluate hippo-proxy retrieval on official LoCoMo benchmark")
    ap.add_argument("--dataset", default="", help="Path to locomo10.json")
    ap.add_argument("--download", action="store_true", help="Auto-download locomo10.json into /tmp/locomo10.json")
    ap.add_argument("--max-convs", type=int, default=0, help="Limit number of conversations (0 = all 10)")
    ap.add_argument("--json", default="", help="Write JSON report to path")
    args = ap.parse_args(argv)

    path = Path(args.dataset) if args.dataset else Path("/tmp/locomo10.json")
    if not path.exists():
        if not args.download:
            print(f"Dataset not found: {path}. Pass --dataset <path> or --download.")
            return 1
        print(f"Downloading LoCoMo from {LOCOMO_URL} -> {path} ...")
        urllib.request.urlretrieve(LOCOMO_URL, path)

    rep = evaluate_locomo(path, max_convs=args.max_convs)
    print(f"LoCoMo Retrieval Benchmark ({rep['conversations']} conversations, {rep['total_turns']} turns, {rep['total_qas']} answerable QAs)")
    print(f"Avg full-history tokens/conv: {rep['avg_full_conv_tokens']:,.0f} | Retrieval latency: p50={rep['latency_p50_ms']:.2f}ms, p95={rep['latency_p95_ms']:.2f}ms\n")
    print(f"{'K':<5}{'Evidence Recall (Any)':>23}{'Evidence Recall (All)':>23}{'Session Recall':>17}{'Avg Tok':>10}{'Savings':>10}")
    print("-" * 88)
    for k, m in rep["by_k"].items():
        print(f"@{k:<4}{m['evidence_recall_any']*100:>22.1f}%{m['evidence_recall_all']*100:>22.1f}%"
              f"{m['session_recall']*100:>16.1f}%{m['avg_tokens']:>10.0f}{m['token_savings_pct']:>9.1f}%")
    print("\nBy Category (Evidence Any-Hit Recall):")
    for cname, cm in rep["by_category"].items():
        print(f"  {cname:<14} (n={cm['n']:<4})  R@5={cm['recall@5']*100:5.1f}%  R@10={cm['recall@10']*100:5.1f}%  R@20={cm['recall@20']*100:5.1f}%")

    if args.json:
        Path(args.json).write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
