"""Store 记忆巩固与合并撤销。"""

from __future__ import annotations

import json
from typing import Any, Sequence

from .store_base import _now

class StoreConsolidateMixin:
    # ------------------------------------------------------------ M15 巩固
    def consolidate_rows(self, session: str, *, gap_days: int = 30,
                         limit: int = 0) -> list[dict[str, Any]]:
        """巩固的输入：可能重复的事件。

        只要 `kind='event'`——fact / regret / plan 这些是**不同类型**的记忆，
        两条 plan 就算措辞一样也不能合并（一个是"周三交报告"，一个是
        "周五复查"，共享"要去"不代表是同一件事）。
        手册 §M15.1 明确排除，这里落在 SQL 上，比在业务层判断更可靠。

        `superseded_by IS NULL` 必须带：已经并进别人的事件不能再当主记录，
        否则会出现 A→B 且 B→C 的链，最后谁取代谁说不清。
        """
        sql = ("SELECT id, session, event_time, ingest_time, keywords, summary, raw,"
               " weight, w0, recall_count, tier, pinned"
               " FROM events WHERE session = ? AND kind = 'event'"
               "   AND archived = 0 AND superseded_by IS NULL")
        args: list[Any] = [session]
        sql += " ORDER BY event_time, id"
        if limit:
            sql += " LIMIT ?"
            args.append(int(limit))
        return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def merge_into(self, master_id: int, member_ids: Sequence[int], *,
                   keywords: str | None = None, summary: str | None = None,
                   recall_count: int | None = None) -> int:
        """把 member_ids 并进 master_id（M15.2）。返回实际并掉的条数。

        三个字段各自可选，是因为**摘要重生成可能失败**。失败时不能连带
        把 supersede 也回滚——那样这一轮就白跑了；但也不能假装摘要改过了。
        所以拆开：supersede 先做（结构变更，必须成），摘要后做（内容变更，
        失败就保留主记录原摘要，关键词仍取并集保证检索不丢）。

        `keywords` 传的是**并集**：被并掉的事件不再出现在检索结果里，
        它们的词如果不同步到主记录，那些说法就再也搜不到了——
        这是合并最隐蔽的损失（原文还在，但找不到）。
        """
        members = [int(x) for x in member_ids if int(x) != int(master_id)]
        if not members:
            return 0
        with self.tx():
            marks = ",".join("?" * len(members))
            cur = self.conn.execute(
                f"UPDATE events SET superseded_by = ?"
                f" WHERE id IN ({marks}) AND superseded_by IS NULL",
                (int(master_id), *members),
            )
            n = cur.rowcount

            sets: list[str] = []
            vals: list[Any] = []
            if recall_count is not None:
                sets.append("recall_count = ?")
                vals.append(int(recall_count))
            if summary is not None:
                sets.append("summary = ?")
                vals.append(summary)
            if keywords is not None:
                sets.append("keywords = ?")
                vals.append(keywords)
            if sets:
                self.conn.execute(
                    f"UPDATE events SET {', '.join(sets)} WHERE id = ?",
                    (*vals, int(master_id)),
                )
            if keywords is not None:
                tokens = [t.lower() for t in keywords.split() if t]
                self.conn.execute(
                    "DELETE FROM kw_index WHERE event_id = ?", (int(master_id),))
                if tokens:
                    self.conn.executemany(
                        "INSERT OR IGNORE INTO kw_index(token, event_id) VALUES (?,?)",
                        [(t, int(master_id)) for t in tokens],
                    )
            # 被并掉的事件从倒排里摘掉。它们的词已经进了主记录的并集，
            # **一条检索能力都不会丢**；留着只会让每轮检索多捞一批注定被
            # `superseded_by IS NULL` 过滤掉的 id——倒排越长这个浪费越大。
            # 撤销时靠 events.keywords 重建（见 unmerge）。
            self.conn.execute(
                f"DELETE FROM kw_index WHERE event_id IN ({marks})", tuple(members))
        return n

    def log_consolidation(self, *, session: str, master_id: int,
                          member_ids: Sequence[int], strong: bool, score: float,
                          summary_old: str = "", summary_new: str = "",
                          tokens: int = 0, cost: float = 0.0,
                          ts: int | None = None) -> int:
        """记一条巩固日志。**每次合并都必须写**，否则撤销无从谈起。"""
        with self.tx():
            cur = self.conn.execute(
                "INSERT INTO consolidation_log(ts, session, master_id, member_ids,"
                " n_merged, strong, score, summary_old, summary_new, tokens, cost)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (ts if ts is not None else _now(), session, int(master_id),
                 json.dumps([int(x) for x in member_ids], ensure_ascii=False),
                 len(member_ids), 1 if strong else 0, float(score),
                 summary_old, summary_new, int(tokens), float(cost)),
            )
        return int(cur.lastrowid)

    def unmerge(self, master_id: int) -> list[int]:
        """撤销某个主记录上的合并（弱判据合并专用）。返回被放回的 id。

        **只放 superseded_by，不回滚摘要和关键词**。理由：摘要可能已经
        被后续的抽取改过，回滚会覆盖掉更新内容；关键词取并集是无损的，
        留着反而让主记录更好检索。撤销要解决的是"这几条不该合"，
        不是"把库恢复到合并前那一秒"。
        """
        rows = self.conn.execute(
            "SELECT id, member_ids FROM consolidation_log"
            " WHERE master_id = ? AND undone_at IS NULL", (int(master_id),)
        ).fetchall()
        freed: list[int] = []
        now = _now()
        with self.tx():
            for r in rows:
                ids = [int(x) for x in json.loads(r["member_ids"] or "[]")]
                if not ids:
                    continue
                marks = ",".join("?" * len(ids))
                self.conn.execute(
                    f"UPDATE events SET superseded_by = NULL"
                    f" WHERE id IN ({marks}) AND superseded_by = ?",
                    (*ids, int(master_id)),
                )
                # 倒排条目在合并时被摘掉了，这里按 events.keywords 重建。
                # 不重建的话，撤销之后这些事件"在库里但搜不到"——
                # 比不撤销还糟：用户以为恢复了，实际还是查不出来。
                for i in ids:
                    row = self.conn.execute(
                        "SELECT keywords FROM events WHERE id = ?", (i,)).fetchone()
                    toks = [t.lower() for t in (row["keywords"] or "").split() if t]
                    if toks:
                        self.conn.executemany(
                            "INSERT OR IGNORE INTO kw_index(token, event_id) VALUES (?,?)",
                            [(t, i) for t in toks],
                        )
                freed.extend(ids)
            self.conn.execute(
                "UPDATE consolidation_log SET undone_at = ? WHERE master_id = ?"
                " AND undone_at IS NULL", (now, int(master_id)),
            )
        return freed

    def consolidation_stats(self, session: str = "") -> dict[str, Any]:
        cond, args = "", []
        if session:
            cond = " WHERE session = ?"
            args.append(session)
        row = self.conn.execute(
            "SELECT count(*) AS batches, coalesce(sum(n_merged), 0) AS merged,"
            " coalesce(sum(CASE WHEN strong = 1 THEN n_merged ELSE 0 END), 0) AS strong,"
            " coalesce(sum(CASE WHEN strong = 0 THEN n_merged ELSE 0 END), 0) AS weak,"
            " coalesce(sum(CASE WHEN undone_at IS NOT NULL THEN n_merged ELSE 0 END), 0)"
            "   AS undone"
            f" FROM consolidation_log{cond}", tuple(args),
        ).fetchone()
        return {k: int(row[k] or 0) for k in
                ("batches", "merged", "strong", "weak", "undone")}
