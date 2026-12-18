"""Store 钉住、窗口统计与实体关联操作。"""

from __future__ import annotations

from typing import Any, Iterable, Sequence

from .models import Event
from .store_base import StoreError, _now

class StorePinLinksMixin:
    # ------------------------------------------------------------ M16.2 钉住
    def set_pinned(self, event_id: int, pinned: bool = True) -> bool:
        """钉住 / 撤销钉住。返回这条事件现在是不是 pinned。

        钉住时顺手把 `tier` 改成 1（hot）：pinned 的语义是"永远在场"，
        而 tier 决定注入格式。不改的话，一条用户明确要求记住的事会以
        cold 的"仅关键词"形态出现——形式上在场，实际上等于没记住。

        撤销时**不**把 tier 改回去：它会由下一次 `recompute` 按权重算，
        手改回去等于替公式做决定。
        """
        with self.tx():
            if pinned:
                cur = self.conn.execute(
                    "UPDATE events SET pinned = 1, tier = 1 WHERE id = ?",
                    (int(event_id),))
            else:
                cur = self.conn.execute(
                    "UPDATE events SET pinned = 0 WHERE id = ?", (int(event_id),))
        return bool(pinned and cur.rowcount)

    def count_pinned(self, session: str) -> int:
        return int(self.conn.execute(
            "SELECT count(*) FROM events WHERE session = ? AND pinned = 1"
            " AND archived = 0 AND superseded_by IS NULL", (session,)).fetchone()[0])

    def pin_warn_once(self, session: str, n: int, tokens: int) -> bool:
        """C 段超预算时"提醒一次"。返回 True 表示这次该提醒。

        为什么不是"只提醒一次然后永远不提"：用户清理到 8 条以下之后又攒到
        12 条，是**新的一次失控**，该再说一声。所以判据是"上次提醒时的条数"
        而不是一个布尔。反过来，只要条数没涨就不重复——每轮都提一次
        会让提醒变成噪声，用户连看都不看。
        """
        if n <= 0:
            return False
        mark = self.get_state(session, "pin_warned_at", "0")
        last = int(mark.split(":")[0] or 0) if mark else 0
        if n > last:
            with self.tx():
                self.set_state(session, "pin_warned_at", f"{n}:{tokens}")
            return True
        return False

    def raws_of_session(self, session: str, *, skip_kind: str = "") -> list[str]:
        """一个 session 里所有事件的原文。

        评测用：要算 raw 锚定率，必须拿到"入过库的 raw"，
        而不是"模型说过但被丢弃的 raw"。两者差得远，混起来算会高估。

        skip_kind="raw" 可以排掉降级兜底事件——它们的 raw 是整窗对话，
        一定能锚上，算进分母会虚高锚定率。
        """
        sql = ("SELECT raw FROM events WHERE session = ? AND archived = 0")
        args: list[Any] = [session]
        if skip_kind:
            sql += " AND kind != ?"
            args.append(skip_kind)
        rows = self.conn.execute(sql + " ORDER BY id", tuple(args)).fetchall()
        return [str(r["raw"]) for r in rows]

    def summary_flag_counts(self, session: str) -> dict[str, int]:
        """摘要质量标记的计数。评测和 `hippo stats` 都要看这两个数。

        分开统计是刻意的：truncated 上升说明"我们砍得多了"（可以改阈值），
        flagged 上升说明"模型写得差了"（要改 prompt）。合成一个数就分不清了。
        """
        row = self.conn.execute(
            "SELECT coalesce(sum(summary_truncated),0) AS t,"
            " coalesce(sum(summary_flagged),0) AS f, count(*) AS n"
            " FROM events WHERE session = ? AND archived = 0 AND kind != 'raw'",
            (session,)).fetchone()
        return {"truncated": int(row["t"]), "flagged": int(row["f"]),
                "n": int(row["n"])}

    def summary_flag_totals(self) -> dict[str, int]:
        """全库的摘要标记合计。

        **不能按 `list_sessions()` 循环累加**——那个列表来自 turns 表，
        而事件可能存在于没有 turn 记录的会话里（导入、回放、手动补录）。
        按 turns 遍历会漏掉它们，表现是"统计少了一段"，且不报错。
        """
        row = self.conn.execute(
            "SELECT coalesce(sum(summary_truncated),0) AS t,"
            " coalesce(sum(summary_flagged),0) AS f, count(*) AS n"
            " FROM events WHERE archived = 0 AND kind != 'raw'").fetchone()
        return {"truncated": int(row["t"]), "flagged": int(row["f"]),
                "n": int(row["n"])}

    def event_ids_of_session(self, session: str, *, skip_kind: str = "") -> list[int]:
        """同 raws_of_session，但要 id。评测算自召回要用它配对。"""
        sql = "SELECT id FROM events WHERE session = ? AND archived = 0"
        args: list[Any] = [session]
        if skip_kind:
            sql += " AND kind != ?"
            args.append(skip_kind)
        rows = self.conn.execute(sql + " ORDER BY id", tuple(args)).fetchall()
        return [int(r["id"]) for r in rows]

    def window_detail(self, session: str) -> dict[str, list[dict[str, Any]]]:
        """一个 session 抽出来的四类结构化记忆，供人工核对。

        评测必须能一眼看到 facts 的 owner 对不对。
        "fact：用户/宠物/猫" 这种错误，光看事件数永远发现不了——
        数量全对，内容全错，这是最坏的一种"指标绿"。
        """
        facts = [
            {"entity": r["owner"] or "?", "key": r["key"], "value": r["value"],
             "conf": round(float(r["confidence"] or 0), 2)}
            for r in self.conn.execute(
                "SELECT e.canonical AS owner, f.key, f.value, f.confidence "
                "FROM facts f LEFT JOIN entities e ON e.id = f.entity_id "
                "WHERE f.session = ? AND f.valid_to IS NULL ORDER BY f.id",
                (session,)).fetchall()
        ]
        traits = [
            {"entity": r["owner"] or "?", "trait": r["trait"], "status": r["status"]}
            for r in self.conn.execute(
                # card_traits 没有 session 列，只能靠 entity 归属过滤。
                # 写 LEFT JOIN + WHERE e.session 会退化成 INNER JOIN，
                # 行为一样但读起来像在保留孤儿行——这里直接用子查询说清楚。
                "SELECT e.canonical AS owner, t.trait, t.status "
                "FROM card_traits t JOIN entities e ON e.id = t.entity_id "
                "WHERE e.session = ? AND t.valid_to IS NULL ORDER BY t.id",
                (session,)).fetchall()
        ]
        plans = [
            {"content": r["content"], "due": r["due_at"], "recur": r["recur"]}
            for r in self.conn.execute(
                "SELECT content, due_at, recur FROM plans "
                "WHERE session = ? AND fired = 0 ORDER BY id",
                (session,)).fetchall()
        ]
        doubts = [
            {"q": r["question"], "conf": round(float(r["confidence"] or 0), 2)}
            for r in self.conn.execute(
                "SELECT question, confidence FROM doubts "
                "WHERE session = ? AND resolved = 0 ORDER BY id",
                (session,)).fetchall()
        ]
        return {"facts": facts, "traits": traits, "plans": plans, "doubts": doubts}



    def events_of_entity(self, session: str, entity_id: int, limit: int = 200) -> list[int]:
        """某个实体参与过的全部事件，按权重降序。

        002 之前的写法是 `entities LIKE '%3%'`，实体 3 会命中 13/23/30。
        改成走 event_entities：多一次 JOIN，换掉一整类"记忆挂错人"的事故。
        """
        rows = self.conn.execute(
            """
            SELECT e.id FROM event_entities ee JOIN events e ON e.id = ee.event_id
            WHERE ee.entity_id = ? AND e.session = ?
              AND e.archived = 0 AND e.superseded_by IS NULL
            ORDER BY e.weight DESC, e.event_time DESC, e.id DESC
            LIMIT ?
            """,
            (entity_id, session, limit),
        ).fetchall()
        return [int(r["id"]) for r in rows]

    def link_entities(self, event_id: int, entity_ids: Iterable[int]) -> int:
        """补挂实体。已有实体要在事件落库后才知道 id 时用这条路。"""
        pairs = [(event_id, int(e)) for e in entity_ids]
        if not pairs:
            return 0
        with self.tx():
            self.conn.executemany(
                "INSERT OR IGNORE INTO event_entities(event_id, entity_id) VALUES (?,?)",
                pairs,
            )
        return len(pairs)

    def entities_of_event(self, event_id: int) -> list[int]:
        rows = self.conn.execute(
            "SELECT entity_id FROM event_entities WHERE event_id = ? ORDER BY entity_id",
            (event_id,),
        ).fetchall()
        return [int(r["entity_id"]) for r in rows]

    def supersede_event(self, old_id: int, new_id: int) -> bool:
        """把旧事件标成"已被取代"（M9.2 用；M13 摘要迭代也会用）。

        不删旧事件是刻意的：删了之后"我原来住北京"就永久消失，
        而用户问"我以前住哪"时恰恰需要它。`superseded_by` 是软删除，
        检索默认看不见（L1 的 `superseded_by IS NULL`），历史查询能看见。

        自指（old==new）直接拒绝：那会让事件从默认检索里凭空消失，
        而它并没有被任何东西取代。
        """
        if int(old_id) == int(new_id):
            raise StoreError("事件不能取代自己")
        with self.tx():
            cur = self.conn.execute(
                "UPDATE events SET superseded_by = ? WHERE id = ? AND superseded_by IS NULL",
                (int(new_id), int(old_id)),
            )
        return cur.rowcount > 0

    def touch_events(self, ids: Sequence[int], when: int | None = None) -> int:
        """被注入上下文后调用：recall_count += 1、last_access 刷新（M14.3）。"""
        if not ids:
            return 0
        ts = when if when is not None else _now()
        marks = ",".join("?" * len(ids))
        with self.tx():
            cur = self.conn.execute(
                f"UPDATE events SET recall_count = recall_count + 1, last_access = ? "
                f"WHERE id IN ({marks})",
                (ts, *ids),
            )
        return cur.rowcount

    def delete_event(self, event_id: int) -> bool:
        """物理删除。**只给测试和维护用**，正常业务走 archived / superseded_by。

        数据库层有触发器拦 DELETE，这里临时把开关打开。开关和删除在同一个
        事务里，所以删除失败时开关不会残留——否则库会长期处于"可以删"的状态，
        等于铁律失效而没人知道。
        """
        with self.tx():
            self.conn.execute(
                "INSERT OR REPLACE INTO maint_flags(key, value) VALUES ('allow_event_delete','1')")
            cur = self.conn.execute("DELETE FROM events WHERE id = ?", (event_id,))
            self.conn.execute("DELETE FROM maint_flags WHERE key = 'allow_event_delete'")
        return cur.rowcount > 0

