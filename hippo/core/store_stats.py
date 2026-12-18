"""Store 抽取运行统计、指标、看板快照与权重重算。"""

from __future__ import annotations

import json
import time
from typing import Any, Iterable, Sequence

from .db import table_exists
from .models import Metric
from .store_base import _now

class StoreStatsMixin:
    # ------------------------------------------------------------------ extract_runs
    _RUN_COLS = (
        "status", "n_events", "n_facts", "n_traits", "n_plans", "n_doubts",
        "verbatim_fail", "attempts", "prompt_tokens", "completion_tokens",
        # 004：缓存命中与思考 token。没有这两列，D13 的"省 36%"永远只是推断。
        "cached_tokens", "reasoning_tokens",
        "cost", "latency_ms", "error",
    )

    def record_run(
        self,
        *,
        session: str,
        start_idx: int,
        end_idx: int,
        status: str,
        **fields: Any,
    ) -> int:
        """登记一次抽取。同窗口重跑覆盖上一条（UNIQUE 约束）。

        这里用 INSERT ... ON CONFLICT 而不是先查再写：
        查+写在并发下会两个都查不到、两个都插。虽然抽取是单线程的，
        但"以后改成并发"这件事迟早会发生。
        """
        data: dict[str, Any] = {}
        fields = {**fields, "status": status}
        for c in self._RUN_COLS:
            v = fields.get(c)
            if v is None:
                v = 0.0 if c == "cost" else (0 if c != "error" else None)
            if c == "attempts" and not v:
                v = 1
            data[c] = v
        cols = ["session", "start_idx", "end_idx", *self._RUN_COLS, "created"]
        vals = [session, start_idx, end_idx, *[data[c] for c in self._RUN_COLS], _now()]
        updates = ", ".join(f"{c} = excluded.{c}" for c in ("status", *self._RUN_COLS, "created"))
        with self.tx():
            cur = self.conn.execute(
                f"INSERT INTO extract_runs({','.join(cols)}) "
                f"VALUES ({','.join('?' * len(cols))}) "
                f"ON CONFLICT(session, start_idx, end_idx) DO UPDATE SET {updates}",
                tuple(vals),
            )
        return int(cur.lastrowid or 0)

    def run_stats(self, session: str | None = None, since: int | None = None) -> dict[str, Any]:
        """抽取成功率与花费。R-5.2 的数字直接从这里出。"""
        cond = ["created >= ?"]
        params: list[Any] = [since or 0]
        if session:
            cond.append("session = ?")
            params.append(session)
        rows = self.conn.execute(
            f"SELECT status, count(*) AS n, sum(n_events) AS ev,"
            f" sum(verbatim_fail) AS vf, sum(cost) AS cost,"
            f" sum(prompt_tokens) AS pt, sum(cached_tokens) AS ct,"
            f" sum(reasoning_tokens) AS rt"
            f" FROM extract_runs WHERE {' AND '.join(cond)} GROUP BY status",
            tuple(params),
        ).fetchall()
        out: dict[str, Any] = {r["status"]: int(r["n"]) for r in rows}
        total = sum(out.values())
        ok = out.get("ok", 0)
        # 分母只算"真的调过模型"的窗口。skipped 是被预筛挡掉的，
        # 算进分母会让成功率看起来像 50%，而其实一次都没失败。
        attempted = ok + out.get("degraded", 0) + out.get("error", 0)
        out["total"] = total
        out["attempted"] = attempted
        out["success_rate"] = round(ok / attempted, 4) if attempted else 0.0
        out["events"] = sum(int(r["ev"] or 0) for r in rows)
        out["verbatim_fail"] = sum(int(r["vf"] or 0) for r in rows)
        out["cost"] = round(sum(float(r["cost"] or 0) for r in rows), 6)
        out["prompt_tokens"] = sum(int(r["pt"] or 0) for r in rows)
        out["cached_tokens"] = sum(int(r["ct"] or 0) for r in rows)
        out["reasoning_tokens"] = sum(int(r["rt"] or 0) for r in rows)
        # 命中率只在"真调过模型"的窗口上有意义
        out["cache_hit_rate"] = (
            round(out["cached_tokens"] / out["prompt_tokens"], 4)
            if out["prompt_tokens"] else 0.0)
        return out

    # ------------------------------------------------------------------ metrics
    def add_metric(self, metric: Metric | None = None, **kwargs: Any) -> int:
        data = (metric.model_dump() if metric else {}) | kwargs
        data.setdefault("ts", _now())
        cols = [c for c in (
            "ts", "session", "req_id", "t0", "t1", "t2", "t3",
            "prompt_tokens", "completion_tokens", "cached_tokens", "cost",
        ) if c in data]
        with self.tx():
            cur = self.conn.execute(
                f"INSERT INTO metrics({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                tuple(data[c] for c in cols),
            )
        return int(cur.lastrowid)

    def token_sum(self, since: int | None = None,
                  until: int | None = None, *,
                  session: str | None = None) -> dict[str, float]:
        """统计窗口内的真实用量（M27.3 日预算按这个数）。

        `until` 是必须的，不是为对称好看：熔断测试要用固定时刻回放，
        只给 since 会把"今天晚些时候"的行也算进来，于是降级判定在测试里
        永远成立、在线上却提前一天触发。上半开区间 [since, until)。
        """
        row = self.conn.execute(
            "SELECT coalesce(sum(prompt_tokens),0) AS p,"
            " coalesce(sum(completion_tokens),0) AS c,"
            " coalesce(sum(cached_tokens),0) AS k,"
            " coalesce(sum(cost),0) AS cost, count(*) AS n"
            " FROM metrics WHERE ts >= ? AND ts < ?"
            + (" AND session = ?" if session else ""),
            (since or 0, until or 2 ** 62, *([session] if session else [])),
        ).fetchone()
        return {
            "prompt_tokens": int(row["p"]), "completion_tokens": int(row["c"]),
            "cached_tokens": int(row["k"]), "cost": float(row["cost"]),
            "calls": int(row["n"]),
        }

    def extract_token_sum(self, since: int | None = None,
                          until: int | None = None, *,
                          session: str | None = None) -> dict[str, float]:
        """抽取调用的用量。

        为什么要单独一条：`metrics` 只记**对话**请求（proxy 那条链路），
        抽取是后台任务，它的 token 只落在 `extract_runs`。只读 metrics 的话，
        F 段（每 5 轮一次全窗口抽取）的钱完全看不见——重度用户每天 100 轮
        就是 20 次抽取，忽略它等于漏掉一半成本。
        """
        row = self.conn.execute(
            "SELECT coalesce(sum(prompt_tokens),0) AS p,"
            " coalesce(sum(completion_tokens),0) AS c,"
            " coalesce(sum(cached_tokens),0) AS k,"
            " coalesce(sum(cost),0) AS cost, count(*) AS n"
            " FROM extract_runs WHERE created >= ? AND created < ?"
            " AND status IN ('ok', 'degraded', 'error')"
            + (" AND session = ?" if session else ""),
            (since or 0, until or 2 ** 62, *([session] if session else [])),
        ).fetchone()
        return {
            "prompt_tokens": int(row["p"]), "completion_tokens": int(row["c"]),
            "cached_tokens": int(row["k"]), "cost": float(row["cost"]),
            "calls": int(row["n"]),
        }

    # ------------------------------------------------------------------ stats
    def ping(self) -> bool:
        """健康检查。

        放在 DAO 里而不是路由里，是为了守住"SQL 只在 core"这条线——
        一旦开了口子，半年后 adapters 里会长出二十条散装 SQL。
        """
        self.conn.execute("SELECT 1").fetchone()
        return True

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for t in ("events", "entities", "card_traits", "facts", "doubts",
                  "plans", "affect", "ledger", "turns", "metrics", "kw_index",
                  "event_entities", "extract_runs"):
            if table_exists(self.conn, t):
                out[t] = int(self.conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0])
        return out

    def board_snapshot(self, *, limit: int = 120) -> dict[str, Any]:
        """DSH 记忆看板的数据快照（只读，M30）。

        三层映射照 dsh-plugin-xujie-memory 0.8 的语义：
          语义 semantic  = 事实 + 角色特征 + 实体
          情节 episodic  = 事件（摘要 + 原文预览 + 关键词）
          工作 working   = 最近用户消息 + 未解决疑问
        节点与边都来自真实库；前端只负责画。
        """
        counts = self.counts()
        tiers = {"hot": 0, "warm": 0, "cold": 0}
        try:
            for k, n in self.tier_distribution().items():
                tiers[{1: "hot", 2: "warm", 3: "cold"}.get(int(k), "warm")] = int(n)
        except Exception:  # noqa: BLE001
            pass

        events = [dict(r) for r in self.conn.execute(
            "SELECT id, session, event_time, summary, substr(raw, 1, 240) AS raw_preview,"
            " keywords, tier, weight, pinned FROM events WHERE archived = 0"
            " ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]
        facts = [dict(r) for r in self.conn.execute(
            "SELECT id, key, value, session, entity_id, confidence FROM facts"
            " WHERE valid_to IS NULL ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]
        entities = [dict(r) for r in self.conn.execute(
            "SELECT id, canonical, type, confidence, aliases FROM entities"
            " WHERE merged_into IS NULL ORDER BY last_seen DESC LIMIT ?", (limit,)).fetchall()]
        traits = [dict(r) for r in self.conn.execute(
            "SELECT id, entity_id, trait, evidence, confidence FROM card_traits"
            " WHERE valid_to IS NULL ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]
        turns = [dict(r) for r in self.conn.execute(
            "SELECT session, idx, role, substr(content, 1, 160) AS content, ts FROM turns"
            " WHERE role = 'user' ORDER BY ts DESC, idx DESC LIMIT 20").fetchall()]
        doubts = [dict(r) for r in self.conn.execute(
            "SELECT id, session, question, impact, cost FROM doubts"
            " WHERE resolved = 0 AND converted = 0 ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]
        links: list[dict[str, Any]] = []
        if table_exists(self.conn, "event_entities"):
            links = [dict(r) for r in self.conn.execute(
                "SELECT event_id, entity_id FROM event_entities").fetchall()]

        nodes: list[dict[str, Any]] = []
        index: dict[str, int] = {}

        def add(node: dict[str, Any]) -> None:
            if node["id"] in index:
                return
            index[node["id"]] = len(nodes)
            nodes.append(node)

        for e in events:
            # 海马体自己的分层：重点标注层（pinned）与遗忘权重池（其余事件）。
            add({"id": f"event:{e['id']}",
                 "layer": "pinned" if e["pinned"] else "forgotten", "kind": "event",
                 "content": e["summary"] or e["raw_preview"] or "",
                 "priority": float(e["weight"] or 0.0), "ts": e["event_time"],
                 "session": e["session"], "keywords": e["keywords"] or "",
                 "tier": e["tier"], "raw": e["raw_preview"], "pinned": e["pinned"]})
        for f in facts:
            add({"id": f"fact:{f['key']}", "layer": "persistent", "kind": "fact",
                 "content": f"{f['key']} = {f['value']}",
                 "priority": float(f["confidence"] or 0.5) * 2.0,
                 "session": f["session"], "entity_id": f["entity_id"]})
        for t in traits:
            evidence = (t["evidence"] or "").strip()
            add({"id": f"trait:{t['id']}", "layer": "persistent", "kind": "trait",
                 "content": (f"{t['trait']}：{evidence}" if evidence else str(t["trait"])),
                 "priority": float(t["confidence"] or 0.5) * 2.0,
                 "entity_id": t["entity_id"]})
        for en in entities:
            add({"id": f"entity:{en['id']}", "layer": "persistent", "kind": "entity",
                 "content": en["canonical"],
                 "priority": float(en["confidence"] or 0.5) * 2.0,
                 "type": en["type"], "aliases": en["aliases"]})
        for d in doubts:
            # 存疑池是外挂，不进三层；前端单独一个视图展示。
            add({"id": f"doubt:{d['id']}", "layer": "doubt", "kind": "doubt",
                 "content": d["question"], "priority": float(d["impact"] or 0.5) * 2.0,
                 "session": d["session"]})

        edges: list[dict[str, str]] = []

        def link(a: str, b: str) -> None:
            if a in index and b in index and a != b:
                edges.append({"source": a, "target": b})

        by_session: dict[str, list[str]] = {}
        for e in events:
            by_session.setdefault(e["session"] or "", []).append(f"event:{e['id']}")
        for ids in by_session.values():
            for i in range(1, min(len(ids), 8)):
                link(ids[i - 1], ids[i])
        for l in links:
            link(f"event:{l['event_id']}", f"entity:{l['entity_id']}")
        for f in facts:
            if f.get("entity_id"):
                link(f"fact:{f['key']}", f"entity:{f['entity_id']}")
        for t in traits:
            if t.get("entity_id"):
                link(f"trait:{t['id']}", f"entity:{t['entity_id']}")

        return {"counts": counts, "tiers": tiers, "nodes": nodes, "edges": edges,
                "events": events, "facts": facts, "entities": entities,
                "turns": turns, "doubts": doubts}

    def giveup_stats(self, *, session: str | None = None,
                     top: int = 10) -> list[dict[str, Any]]:
        """按 (level, reason) 聚合弃权记录，次数降序。M22.3 的能力地图。

        reason 存在 summary 的"原因："之后；level 是专门列（013 迁移）。
        为什么不在 Python 里聚合：事件可能有几万条，SQL 的 GROUP BY
        在索引外也只要一次扫描，而全量拉进内存是几百毫秒起。
        """
        cond = " AND session = ?" if session else ""
        args: list = [session] if session else []
        args.append(top)
        rows = self.conn.execute(
            f"""
            SELECT giveup_level AS level,
                   trim(substr(summary, instr(summary, '原因：') + 3)) AS reason,
                   count(*) AS n
            FROM events
            WHERE kind = 'giveup' AND archived = 0{cond}
            GROUP BY giveup_level, reason
            ORDER BY n DESC, reason
            LIMIT ?
            """,
            args,
        ).fetchall()
        return [{"level": r["level"] or "?", "reason": r["reason"] or "",
                 "n": int(r["n"])} for r in rows]

    def giveup_warn_once(self, session: str, reason: str, n: int,
                         threshold: int = 5) -> bool:
        """同一 reason 攒够 threshold 次 → 提醒一次（M22.3 验收 #3）。

        和 pin_warn_once 同构：判据是"这条 reason 是否提醒过"，不是
        一个全局布尔——不同 reason 各自算，同一个 reason 清理后
        再攒到 5 次是"新的一次反复"，该再说一声……但清理无法发生
        （历史不会消失），所以同一个 reason 一辈子只提一次。
        """
        if n < threshold:
            return False
        marked = self.get_state(session, "giveup_warned", "")
        done = set(x for x in marked.split("\x1f") if x)
        if reason in done:
            return False
        done.add(reason)
        with self.tx():
            self.set_state(session, "giveup_warned", "\x1f".join(sorted(done)))
        return True

    def tier_distribution(self) -> dict[int, int]:
        rows = self.conn.execute(
            "SELECT tier, count(*) AS n FROM events GROUP BY tier"
        ).fetchall()
        return {int(r["tier"]): int(r["n"]) for r in rows}

    # ------------------------------------------------------------------ 权重重算（M14.2）
    def decay_rows(self, *, session: str | None = None,
                   after: int = 0, limit: int = 0) -> list[dict[str, Any]]:
        """重算权重需要的最小字段集。

        **刻意不返回 Event**。10 万条 Event 要过 10 万次 pydantic 校验，
        光构造就要几秒，而重算只需要 6 个字段。这条查询走
        `idx_events_session_tier` 的覆盖不够（要回表），但比构造对象便宜得多。

        `archived=1` 的跳过：归档就是"不再参与召回"，权重对它没意义。
        """
        sql = ("SELECT id, session, w0, tier, weight, pinned, recall_count,"
               " last_access, ingest_time FROM events WHERE archived = 0")
        args: list[Any] = []
        if session:
            sql += " AND session = ?"
            args.append(session)
        if after:
            sql += " AND id > ?"
            args.append(int(after))
        sql += " ORDER BY id"
        if limit:
            sql += " LIMIT ?"
            args.append(int(limit))
        return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def set_weights(self, rows: Sequence[tuple[int, float, int]],
                    *, chunk: int = 2000) -> int:
        """批量写回 (id, weight, tier)。

        用 executemany 而不是逐条 UPDATE：10 万条逐条提交在 SQLite 上要
        十几秒（每条一次隐式事务），executemany 在同一个事务里是 0.2 秒级。

        分批提交是为了"百万级不把读挡住"——一个大事务持锁太久，
        代理那边的每次检索都会被卡住。
        """
        if not rows:
            return 0
        n = 0
        with self.tx():
            for i in range(0, len(rows), chunk):
                part = rows[i:i + chunk]
                self.conn.executemany(
                    "UPDATE events SET weight = ?, tier = ? WHERE id = ?",
                    [(float(w), int(t), int(i2)) for i2, w, t in part],
                )
                n += len(part)
        return n

