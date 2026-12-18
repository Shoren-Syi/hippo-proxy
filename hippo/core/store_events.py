"""Store 事件 CRUD 与基础查询。"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Iterable, Sequence

from .models import (
    Affect, CardTrait, Curiosity, Doubt, Entity, Event, Fact, LedgerEntry, Metric,
    Plan, Turn,
)
from .keywords import clean_values as _clean_values_import
from .schema import anchor_raw
from .store_base import (
    StoreError, _BULK_EVENT_SQL, _CREATE_FTS_TRIGGERS, _FTS_TRIGGERS, _dedupe_tokens, _now, _split_tokens, log,
)

class StoreEventsMixin:
    # ------------------------------------------------------------------ events
    def add_event(
        self,
        *,
        session: str,
        raw: str,
        summary: str = "",
        keywords: str | Sequence[str] = "",
        event_time: int | None = None,
        event_time_end: int | None = None,
        ingest_time: int | None = None,
        tier: int = 2,
        w0: float = 0.5,
        weight: float | None = None,
        arousal: float = 0.0,
        importance: int = 3,
        values: Sequence[str] | None = None,
        entities: Iterable[int] | None = None,
        source: str = "user",
        kind: str = "event",
        pinned: int = 0,
        time_precision: str = "day",
        time_guessed: int = 0,
        summary_truncated: int = 0,
        summary_flagged: int = 0,
        source_text: str | None = None,
        precleaned: bool = False,
        giveup_level: str = "",
    ) -> int:
        if not raw or not raw.strip():
            raise StoreError("raw 不可为空：原文是唯一真相源")
        # 写入时校验，而不是只靠数据库触发器。触发器防的是"事后改"，
        # 这里防的是"一开始就写了个模型润色过的句子"——后者更常见，
        # 因为 raw 是模型给的，而模型天生喜欢把话说通顺。
        if source_text is not None and anchor_raw(raw, source_text) != raw:
            raise StoreError(
                "raw 不是原文片段：原文是唯一真相源，请先 anchor_raw() 再入库")
        now = _now()
        ingest_time = ingest_time if ingest_time is not None else now
        event_time = event_time if event_time is not None else ingest_time
        weight = w0 if weight is None else weight
        tokens = _dedupe_tokens(keywords) if precleaned else _split_tokens(keywords)
        tokens_values = _clean_values_import(values)

        with self.tx():
            cur = self.conn.execute(
                """
                INSERT INTO events (
                    session, event_time, event_time_end, ingest_time, last_access,
                    time_precision, time_guessed, tier, weight, w0, arousal,
                    recall_count, keywords, summary, raw, entities,
                    source, kind, pinned, summary_truncated, summary_flagged,
                    giveup_level, importance, key_values
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    session, event_time, event_time_end, ingest_time, None,
                    time_precision, time_guessed, tier, weight, w0, arousal,
                    0, " ".join(tokens), summary, raw,
                    json.dumps(list(entities or []), ensure_ascii=False),
                    source, kind, pinned, int(summary_truncated),
                    int(summary_flagged), giveup_level,
                    max(1, min(5, int(importance))), " ".join(tokens_values),
                ),
            )
            event_id = int(cur.lastrowid)
            index_tokens = list(tokens) + [v.lower() for v in tokens_values if v.strip()]
            if index_tokens:
                self.conn.executemany(
                    "INSERT OR IGNORE INTO kw_index(token, event_id) VALUES (?,?)",
                    # 索引键统一小写：`AI` 和 `ai` 在倒排里必须是同一个键，
                    # 否则用户输 "go" 查不到库里存的 "Go"——而它看起来
                    # 完全正常（检索返回空，AI 说"不记得"）。
                    # 显示用的原文在 events.keywords 里，不受影响。
                    [(t.lower(), event_id) for t in index_tokens],
                )
        return event_id

    def bulk_import_events(self, rows: Iterable[Sequence[Any]]) -> int:
        """批量导入事件。行格式：
        (session, event_time, ingest_time, tier, weight, w0, keywords, summary, raw)

        逐行 add_event 会让 trigram 索引逐条重建，10 万条要 7s；
        这里摘掉触发器批量写、最后一次性 rebuild，约 1.4s。
        归档还原、语料灌库、迁移都走这条路。
        """
        rows = list(rows)
        if not rows:
            return 0
        with self.tx():
            base = int(self.conn.execute(
                "SELECT coalesce(max(id), 0) FROM events").fetchone()[0])
            payload: list[tuple[Any, ...]] = []
            kw_pairs: list[tuple[str, int]] = []
            for i, r in enumerate(rows, start=1):
                if len(r) != 9:
                    raise StoreError("bulk_import_events 每行必须是 9 个字段")
                eid = base + i
                payload.append((eid, *r))
                for t in _split_tokens(r[6]):
                    kw_pairs.append((t, eid))

            for name in _FTS_TRIGGERS:
                self.conn.execute(f"DROP TRIGGER IF EXISTS {name}")
            self.conn.executemany(_BULK_EVENT_SQL, payload)
            if kw_pairs:
                self.conn.executemany(
                    "INSERT OR IGNORE INTO kw_index(token, event_id) VALUES (?,?)",
                    [(t.lower(), eid) for t, eid in kw_pairs],
                )
            for sql in _CREATE_FTS_TRIGGERS:
                self.conn.execute(sql)
            self.conn.execute("INSERT INTO events_fts(events_fts) VALUES ('rebuild')")
        return len(payload)

    def get_event(self, event_id: int) -> Event | None:
        row = self.conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        return Event.from_row(row) if row else None

    def get_events(self, ids: Sequence[int]) -> list[Event]:
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        rows = self.conn.execute(
            f"SELECT * FROM events WHERE id IN ({marks})", tuple(ids)
        ).fetchall()
        by_id = {r["id"]: Event.from_row(r) for r in rows}
        return [by_id[i] for i in ids if i in by_id]   # 保持入参顺序

    def fetch_events(
        self,
        ids: Sequence[int],
        session: str,
        *,
        include_historical: bool = False,
    ) -> list[Event]:
        """按 id 批量取，**过 session / 归档 / 取代**。

        与 `get_events` 的区别：那个是给"我已经知道这个 id 想要它"的调用方用的
        （CLI 单查、测试校验），这个是给检索用的——检索拿到的 id 来自倒排，
        可能是别的 session 的，也可能是已被取代的。

        session 过滤在 Python 里做（理由见 `_kw_fetch`）：写进 SQL 会让
        查询计划器改选 session 索引扫全表。
        """
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        cond = [f"id IN ({marks})", "archived = 0"]
        if not include_historical:
            cond.append("superseded_by IS NULL")
        rows = self.conn.execute(
            f"SELECT * FROM events WHERE {' AND '.join(cond)}", tuple(ids)).fetchall()
        out = []
        for r in rows:
            if r["session"] != session:
                continue
            out.append(Event.from_row(r))
        return out

    def stats_summary(self) -> dict:
        """给面板看的运行状态：有多少没抽、抽了多少、最近一次结果。"""
        def _one(sql: str, params: tuple = ()) -> int:
            row = self.conn.execute(sql, params).fetchone()
            return int(row[0]) if row and row[0] is not None else 0

        last = self.conn.execute(
            "SELECT status, n_events, error, latency_ms, cost, prompt_tokens,"
            " completion_tokens FROM extract_runs ORDER BY id DESC LIMIT 1").fetchone()
        digests = _one("SELECT count(*) FROM session_state WHERE key = 'session_digest'")
        sessions = _one("SELECT count(DISTINCT session) FROM turns")
        return {
            "turns": _one("SELECT count(*) FROM turns"),
            "turns_pending": _one("SELECT count(*) FROM turns WHERE extracted_at IS NULL"),
            "events": _one("SELECT count(*) FROM events WHERE archived = 0"),
            "facts": _one("SELECT count(*) FROM facts WHERE valid_to IS NULL"),
            "traits": _one("SELECT count(*) FROM card_traits"),
            "doubts": _one("SELECT count(*) FROM doubts"),
            "sessions": sessions,
            "digests": digests,
            "last_extract": dict(last) if last else None,
        }

    def count_events(self, session: str) -> int:
        """会话内未归档事件数（检索兜底判断规模用）。"""
        row = self.conn.execute(
            "SELECT count(*) FROM events WHERE session = ? AND archived = 0",
            (session,)).fetchone()
        return int(row[0]) if row else 0

    def merge_event(self, event_id: int, *, keywords: Sequence[str] = (),
                    importance: int = 3, weight: float | None = None) -> bool:
        """把新信息合并进已有事件：关键词取并集、importance/权重取大。

        为什么合并而不是丢弃：同一条记忆被抽两遍时，第二遍常带**新关键词**
        （新的专名、命令、错误码）。直接丢会永久损失这些线索；
        合并只动关键词和权重，raw/summary 保持不变（原文不可变）。
        """
        ev = self.get_event(event_id)
        if ev is None:
            return False
        old = [t for t in str(ev.keywords or "").split() if t]
        merged = list(dict.fromkeys([*old, *[str(k) for k in keywords if k]]))[:8]
        new_weight = max(float(ev.weight or 0.0), float(weight or 0.0))
        new_imp = max(int(getattr(ev, "importance", 3) or 3), int(importance))
        with self.tx():
            self.conn.execute(
                "UPDATE events SET keywords = ?, importance = ?, weight = ?,"
                " w0 = MAX(w0, ?) WHERE id = ?",
                (" ".join(merged), new_imp, new_weight, new_weight, int(event_id)),
            )
            if merged:
                self.conn.executemany(
                    "INSERT OR IGNORE INTO kw_index(token, event_id) VALUES (?,?)",
                    [(t.lower(), int(event_id)) for t in merged],
                )
        return True

    def filter_by_min_weight(self, session: str, ids: Sequence[int],
                             floor: float) -> list[int]:
        """把权重低于 floor 的事件剔掉（只用于"日常检索"）。

        显式回忆（"我以前是不是说过…"）必须绕过它——否则用户明确要找的旧事
        会因为在底层躺久了而永远翻不到，那就不叫遗忘，叫丢失。
        """
        ids = [int(i) for i in ids]
        if not ids or floor <= 0:
            return ids
        marks = ",".join("?" * len(ids))
        rows = self.conn.execute(
            f"SELECT id FROM events WHERE id IN ({marks}) AND archived = 0"
            f" AND weight >= ?", (*ids, float(floor))).fetchall()
        keep = {int(r[0]) for r in rows}
        return [i for i in ids if i in keep]

    def recent_turns(self, session: str, *, limit: int = 2,
                    role: str = "user") -> list[dict]:
        """最近几条原始对话（不按关键词筛）。回答"刚才说了什么"这类问题时兜底。"""
        rows = self.conn.execute(
            "SELECT idx, role, content, ts FROM turns"
            " WHERE session = ? AND role = ? ORDER BY idx DESC LIMIT ?",
            (session, role, int(limit)),
        ).fetchall()
        return [{"idx": int(r["idx"]), "ts": r["ts"], "text": str(r["content"] or "").strip()}
                for r in rows if str(r["content"] or "").strip()]

    def search_turns(self, session: str, terms: Sequence[str], *,
                     limit: int = 3, role: str = "user",
                     scan_limit: int = 5000) -> list[dict]:
        """在原始对话里按子串找（召回兜底，等价 Hy-Memory 的 L1_RAW 层）。

        为什么需要：事件抽取会漏（实测 194 题里 74% 的漏题，答案其实还在
        turns 表里）。这一层不调模型、不加依赖，只在事件没命中时把原话捞出来。
        """
        cleaned = [t.strip() for t in terms if t and len(t.strip()) >= 2][:3]
        if not cleaned:
            return []
        conds = " OR ".join(["content LIKE ?"] * len(cleaned))
        # 扫描边界：只搜最近 scan_limit 条 turn。
        #
        # 为什么必须加：`LIKE '%词%'` 用不上索引，不命中就是全表扫。
        # 10 万条 turn 实测单次 40ms（命中密集时才快，因为命中即停）。
        # 加边界后走 (session, idx) 索引做范围扫描，5000 条约 2ms。
        # 代价：更早的原话不参与兜底——但它们本来就该由事件层负责。
        rows = self.conn.execute(
            f"SELECT idx, role, content, ts FROM turns"
            f" WHERE session = ? AND role = ? AND ({conds})"
            f" AND idx > (SELECT max(idx) FROM turns WHERE session = ?) - ?"
            f" ORDER BY idx DESC LIMIT ?",
            (session, role, *[f"%{t}%" for t in cleaned], session,
             int(max(0, int(scan_limit))), int(limit) * 4),
        ).fetchall()
        out: list[dict] = []
        seen: set[str] = set()
        for row in rows:
            text = str(row["content"] or "").strip()
            key = text[:60]
            if not text or key in seen:
                continue
            seen.add(key)
            out.append({"idx": int(row["idx"]), "ts": row["ts"], "text": text})
            if len(out) >= limit:
                break
        return out

    def search_events_substring(self, session: str, term: str, *,
                                limit: int = 30) -> list[int]:
        """会话内按子串找事件（摘要或原话里出现）。检索兜底用。

        为什么需要它：中文关键词索引只存 2~4 字词，用户问法里的词如果没被
        抽成关键词（很常见），关键词检索就是 0 命中，而答案其实躺在 raw 里。
        LIKE 是全表扫，所以只在小会话里用（调用方负责判断规模）。
        """
        needle = str(term or "").strip()
        if not needle:
            return []
        rows = self.conn.execute(
            "SELECT id FROM events WHERE session = ? AND archived = 0 AND superseded_by IS NULL"
            " AND kind NOT IN ('idle','raw','giveup','regret')"
            " AND (summary LIKE ? OR raw LIKE ?)"
            " ORDER BY importance DESC, weight DESC, event_time DESC LIMIT ?",
            (session, f"%{needle}%", f"%{needle}%", int(limit)),
        ).fetchall()
        return [int(r[0]) for r in rows]

    def recent_events(self, session: str, *, limit: int = 12,
                      since_ts: int | None = None) -> list[Event]:
        """最近写入的几条事件（按入库时间），供入库前去重。"""
        cond = ["session = ?", "archived = 0", "kind = 'event'"]
        params: list[Any] = [session]
        if since_ts is not None:
            cond.append("ingest_time >= ?")
            params.append(int(since_ts))
        params.append(int(limit))
        rows = self.conn.execute(
            f"SELECT id FROM events WHERE {' AND '.join(cond)}"
            " ORDER BY ingest_time DESC, id DESC LIMIT ?", params).fetchall()
        ids = [int(r[0]) for r in rows]
        if not ids:
            return []
        by_id = {e.id: e for e in self.fetch_events(ids, session)}
        return [by_id[i] for i in ids if i in by_id]

    def highlight_events(self, session: str, *, limit: int = 6) -> list[Event]:
        """重点标注层：按"重要度 → 新近"取前几条，每轮固定注入。

        和 `top_events` 的区别：那个是"这次没找到线索，按重要性兜底"，
        这个是**设计要求的常驻层**——不管本轮问什么，最近/最重要的几条
        都得在场，否则模型就不知道"我们刚才在干什么"。
        """
        rows = self.conn.execute(
            # 排除规则和检索层一致：idle/raw/giveup 不是"可说的事"；
            # regret 只允许在"要动手"时作为教训出现，绝不能进常驻标注层。
            "SELECT id FROM events WHERE session = ? AND archived = 0"
            " AND superseded_by IS NULL"
            " AND kind NOT IN ('idle','raw','giveup','regret')"
            " ORDER BY importance DESC, weight DESC, event_time DESC, id DESC LIMIT ?",
            (session, int(limit)),
        ).fetchall()
        ids = [int(r[0]) for r in rows]
        if not ids:
            return []
        by_id = {e.id: e for e in self.fetch_events(ids, session)}
        return [by_id[i] for i in ids if i in by_id]

    def top_events(
        self,
        session: str,
        candidates: Sequence[int],
        *,
        limit: int = 16,
        include_historical: bool = False,
    ) -> list[Event]:
        """候选集里权重最高的几条。L2 的关键词零命中时的兜底（M10.2）。

        为什么要兜底：M9 实测"我几点睡""我吃辣吗"这类查询认不出实体，
        关键词也命中不了（库里存的是"晚11点睡""不吃辣"）。返回空的话
        AI 只能答"不记得"，而事实就在库里。

        这里**不是**按相关度降级，是"这次没找到线索，按重要性给点东西"。
        """
        if not candidates:
            return []
        marks = ",".join("?" * len(candidates))
        cond = [f"id IN ({marks})", "archived = 0"]
        if not include_historical:
            cond.append("superseded_by IS NULL")
        # 多取一些再按 session 滤（同 _kw_fetch 的理由）
        rows = self.conn.execute(
            f"SELECT * FROM events WHERE {' AND '.join(cond)} "
            f"ORDER BY weight DESC, event_time DESC, id DESC LIMIT ?",
            (*candidates, limit * 4)).fetchall()
        out = [Event.from_row(r) for r in rows if r["session"] == session]
        return out[:limit]

    def list_pinned(
        self, session: str, *, include_historical: bool = False,
    ) -> list[Event]:
        """用户钉住的记忆。不管检索命中与否都必须进 prompt。"""
        cond = ["session = ?", "archived = 0", "pinned = 1"]
        if not include_historical:
            cond.append("superseded_by IS NULL")
        rows = self.conn.execute(
            f"SELECT * FROM events WHERE {' AND '.join(cond)} ORDER BY id",
            (session,)).fetchall()
        return [Event.from_row(r) for r in rows]

