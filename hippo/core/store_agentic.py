"""Store 计划提醒、好奇心队列、情绪与预测账本。"""

from __future__ import annotations

import uuid
from typing import Any

from .models import Affect, Curiosity, Plan
from .store_base import _now

class StoreAgenticMixin:
    # ------------------------------------------------------------------ plans
    def add_plan(
        self,
        *,
        session: str,
        due_at: int,
        content: str,
        raw_hint: str | None = None,
        recur: str | None = None,
    ) -> int:
        with self.tx():
            cur = self.conn.execute(
                "INSERT INTO plans(session, due_at, content, raw_hint, recur, created)"
                " VALUES (?,?,?,?,?,?)",
                (session, due_at, content, raw_hint, recur, _now()),
            )
        return int(cur.lastrowid)

    def due_plans(self, now: int | None = None) -> list[Plan]:
        rows = self.conn.execute(
            "SELECT * FROM plans WHERE fired = 0 AND due_at <= ? ORDER BY due_at",
            (now or _now(),),
        ).fetchall()
        return [Plan.from_row(r) for r in rows]

    def recent_fired_plans(self, session: str, *, minutes: int = 10,
                           now_ts: int | None = None) -> list[Plan]:
        """刚触发过的计划（M19.3 注入窗口）。

        为什么不是查 due_plans：scheduler tick 一到点就把 fired 置 1
        （并发安全的代价），pack 再查 due_plans 永远查不到。注入窗口
        用 fired_at：触发后 10 分钟内进过的 pack 都带上 [计划] 段——
        用户不一定秒回，窗口太窄的话模型根本没机会提。
        """
        now = now_ts if now_ts is not None else _now()
        rows = self.conn.execute(
            "SELECT * FROM plans WHERE session = ? AND fired = 1 "
            "AND fired_at >= ? AND fired_at <= ? ORDER BY due_at",
            (session, now - minutes * 60, now),
        ).fetchall()
        return [Plan.from_row(r) for r in rows]

    def mark_plan_fired(self, plan_id: int, missed: bool = False,
                        now: int | None = None) -> bool:
        now = now if now is not None else _now()
        with self.tx():
            cur = self.conn.execute(
                "UPDATE plans SET fired = 1, fired_at = ?, missed = ? "
                "WHERE id = ? AND fired = 0",
                (now, 1 if missed else 0, plan_id),
            )
        return cur.rowcount > 0

    def sweep_missed_plans(self, *, grace_seconds: int = 300,
                           now: int | None = None) -> int:
        """重启补触发标记：到点很久没人管（fired=0 且超 grace）的标 missed=1。

        **不标 fired**——晚到的提醒还是要发，只是注入时要带上
        "这条晚了"的说明。grace 默认 5 分钟：到点后 5 分钟内触发算
        正常延迟，超过说明进程死过或积压过，必须认账。
        返回标记条数。
        """
        now = now if now is not None else _now()
        with self.tx():
            cur = self.conn.execute(
                "UPDATE plans SET missed = 1 "
                "WHERE fired = 0 AND due_at < ? AND missed = 0",
                (now - grace_seconds,),
            )
        return cur.rowcount

    def advance_plan(self, plan_id: int, next_due: int) -> None:
        """周期计划触发后推下一个 due_at（M19.1.4）。

        复用同一行而不是插新行：daily 计划一年 365 条文本几乎一样的
        行没有检索价值——计划的价值在"未来什么时候做什么"，不在
        "过去触发过几次"（attempts 计数够了）。fired 拨回 0 等待
        下一次到点；fired_at 保留上次触发时间，是最近一次的账。
        """
        with self.tx():
            self.conn.execute(
                "UPDATE plans SET fired = 0, fired_at = fired_at, "
                "due_at = ?, missed = 0 WHERE id = ?",
                (next_due, plan_id),
            )

    def defer_plan(self, plan_id: int, *, minutes: int = 10,
                   max_attempts: int = 3, now: int | None = None) -> bool:
        """模型判断"此刻不适合打扰"→ 延后 minutes 再试。

        attempts ≥ max_attempts 时拒绝：第 4 次必须强制发——延后
        无限次等于这条计划永远不执行，比打扰更违背承诺。
        """
        now = now if now is not None else _now()
        with self.tx():
            cur = self.conn.execute(
                "UPDATE plans SET fired = 0, due_at = ?, "
                "attempts = attempts + 1 "
                "WHERE id = ? AND fired = 1 AND attempts < ?",
                (now + minutes * 60, plan_id, max_attempts),
            )
        return cur.rowcount > 0

    # --------------------------------------------------------------- curiosity
    def add_curiosity(self, *, session: str, question: str, gap_kind: str,
                      gap_ref: str, impact: float, urgency: float,
                      novelty: float, priority: float,
                      now: int | None = None) -> int:
        """入队一条想问的话。**入队不等于说出去**（spoken_at 仍为 NULL）。

        分开记是必须的：tick 每 60 秒跑一次，静默时段和"用户正在聊"
        都会让队列里堆着问不出去的问题；把入队当发言的话，一晚上能记
        出 60 次，额度当场失效。
        """
        with self.tx():
            cur = self.conn.execute(
                "INSERT INTO curiosity(session, question, gap_kind, gap_ref,"
                " impact, urgency, novelty, priority, created, outcome)"
                " VALUES (?,?,?,?,?,?,?,?,?,'pending')",
                (session, question, gap_kind, gap_ref, impact, urgency,
                 novelty, priority, now if now is not None else _now()),
            )
        return int(cur.lastrowid)

    def pending_curiosity(self, session: str, *, limit: int = 5,
                          max_age: int | None = None,
                          now: int | None = None) -> list[Curiosity]:
        """队列头部。`max_age` 过滤掉放太久的——三天前想问的一句
        "你搬家了吗"，今天突然冒出来只会让人莫名其妙。"""
        sql = ("SELECT * FROM curiosity WHERE session = ? AND outcome = 'pending'")
        args: list[Any] = [session]
        if max_age is not None:
            sql += " AND created >= ?"
            args.append((now if now is not None else _now()) - max_age)
        sql += " ORDER BY priority DESC, created ASC LIMIT ?"
        args.append(limit)
        return [Curiosity.from_row(r) for r in self.conn.execute(sql, args).fetchall()]

    def next_curiosity(self, session: str, *, max_age: int | None = None,
                       now: int | None = None) -> Curiosity | None:
        """这一轮该说的那一条：队列里优先级最高且没放坏的。"""
        rows = self.pending_curiosity(session, limit=1, max_age=max_age, now=now)
        return rows[0] if rows else None

    def mark_curiosity_spoken(self, cid: int, now: int | None = None) -> bool:
        """说出口。只从 pending 迁到 spoken——重复调用不会二次计数，
        否则额度会被重试逻辑吃掉。"""
        with self.tx():
            cur = self.conn.execute(
                "UPDATE curiosity SET spoken_at = ?, outcome = 'spoken'"
                " WHERE id = ? AND outcome = 'pending'",
                (now if now is not None else _now(), cid),
            )
        return cur.rowcount > 0

    def mark_curiosity_answered(self, cid: int, now: int | None = None) -> bool:
        """用户接了这个话头。只从 spoken 迁——排队中的问题用户根本没看见，
        把它标成"答过了"等于自己骗自己。"""
        with self.tx():
            cur = self.conn.execute(
                "UPDATE curiosity SET answered_at = ?, outcome = 'answered'"
                " WHERE id = ? AND outcome = 'spoken'",
                (now if now is not None else _now(), cid),
            )
        return cur.rowcount > 0

    def sweep_curiosity_ignored(self, *, window: int = 24 * 3600,
                                now: int | None = None) -> int:
        """说出去超过 window 还没人接 → ignored。返回本次标记条数。

        判定放在读的时候做（tick / 打包前），不另设定时器：状态是
        "到现在为止没人接"，它只跟时间有关，不需要事件驱动。
        """
        now = now if now is not None else _now()
        with self.tx():
            cur = self.conn.execute(
                "UPDATE curiosity SET outcome = 'ignored'"
                " WHERE outcome = 'spoken' AND spoken_at < ?",
                (now - window,),
            )
        return int(cur.rowcount)

    def gave_up_curiosity(self, session: str, *, streak: int = 2,
                          within: int = 3 * 86400,
                          now: int | None = None) -> bool:
        """最近 streak 次都说了没人接 → 先别说了。

        只数"已经得出结论"的（answered / ignored），排队中的不算：
        拿 pending 去判断等于惩罚"还没找到机会开口"。

        `within` 是**恢复通道**：没有它，两次冷遇之后就永远闭嘴了——
        而它一旦不说话，也就不可能再被回应，冷遇计数永远下不来。
        三天后再试一次，是"读空气"和"别把自己憋死"的折中。
        """
        now = now if now is not None else _now()
        rows = self.conn.execute(
            "SELECT outcome FROM curiosity WHERE session = ?"
            " AND outcome IN ('answered', 'ignored') AND spoken_at >= ?"
            " ORDER BY spoken_at DESC LIMIT ?", (session, now - within, streak),
        ).fetchall()
        if len(rows) < streak:
            return False
        return all(str(r["outcome"]) == "ignored" for r in rows)

    def count_curiosity_spoken(self, *, session: str = "", since: int = 0,
                               until: int | None = None) -> int:
        sql = "SELECT count(*) FROM curiosity WHERE spoken_at IS NOT NULL AND spoken_at >= ?"
        args: list[Any] = [since]
        if session:
            sql += " AND session = ?"
            args.append(session)
        if until is not None:
            sql += " AND spoken_at < ?"
            args.append(until)
        return int(self.conn.execute(sql, args).fetchone()[0])

    def fact_active_counts(self, session: str) -> dict[str, int]:
        """每个 key 当前 active 的条数（M26 矛盾率用）。

        放在 DAO 而不是让评测直接 `conn.execute`：`test_m1_3_dao` 会扫
        tools/ 目录，而这条 SQL 是"业务口径"（active = valid_to IS NULL），
        散在评测脚本里迟早和 facts.decide_fact 的口径漂移。
        """
        rows = self.conn.execute(
            "SELECT key, count(*) AS n FROM facts"
            " WHERE session = ? AND valid_to IS NULL GROUP BY key",
            (session,)).fetchall()
        return {str(r["key"]): int(r["n"]) for r in rows}

    def count_curiosity(self) -> int:
        return int(self.conn.execute(
            "SELECT count(*) FROM curiosity").fetchone()[0])

    def curiosity_rows(self, session: str = "", *, limit: int = 50,
                       since: int = 0) -> list[Curiosity]:
        sql = "SELECT * FROM curiosity WHERE created >= ?"
        args: list[Any] = [since]
        if session:
            sql += " AND session = ?"
            args.append(session)
        sql += " ORDER BY coalesce(spoken_at, created) DESC LIMIT ?"
        args.append(limit)
        return [Curiosity.from_row(r) for r in self.conn.execute(sql, args).fetchall()]

    def recent_curiosity_refs(self, session: str, *, since: int,
                              limit: int = 200) -> list[tuple[str, str, int]]:
        """(gap_ref, question, created) —— 去重与新颖度都要看历史。

        按 gap_ref 去重只挡得住"同一个缺口"，挡不住"同一件事换个说法"，
        所以调用方还要拿 question 做相似度比对。
        """
        rows = self.conn.execute(
            "SELECT gap_ref, question, created FROM curiosity"
            " WHERE session = ? AND created >= ? ORDER BY created DESC LIMIT ?",
            (session, since, limit),
        ).fetchall()
        return [(str(r["gap_ref"]), str(r["question"]), int(r["created"]))
                for r in rows]

    def curiosity_gaps(self, session: str, *, now: int | None = None,
                       stale_days: int = 30, trait_days: int = 30,
                       fact_days: int = 30,
                       weak_confidence: float = 0.5) -> dict[str, list[dict[str, Any]]]:
        """四类记忆缺口，四条 SQL 一次查完。零 token。

        为什么缺口要由 SQL 算而不是让模型"想想自己还缺什么"：
        模型不知道自己不知道什么——它只会顺着上一句话编。真正的缺口
        是结构性的：有一行过期没解、有个实体除了名字什么都没有、
        有一条事实失效了却没有新值。这些只有库知道。
        """
        now = now if now is not None else _now()
        out: dict[str, list[dict[str, Any]]] = {}

        # ① 过期未解：问过没答案、也没人接话的疑问
        out["doubt"] = [dict(r) for r in self.conn.execute(
            "SELECT id, question, impact, expires, asked_count FROM doubts"
            " WHERE session = ? AND resolved = 0 AND expires <= ?"
            " ORDER BY impact DESC, expires ASC LIMIT 50",
            (session, now)).fetchall()]

        # ② 钉住的事件里提到、但角色卡上一个字都没有的人
        out["entity"] = [dict(r) for r in self.conn.execute(
            "SELECT ent.id AS id, ent.canonical AS canonical,"
            " ent.last_seen AS last_seen, count(ev.id) AS mentions,"
            " max(ev.event_time) AS last_event"
            " FROM events ev"
            " JOIN event_entities ee ON ee.event_id = ev.id"
            " JOIN entities ent ON ent.id = ee.entity_id"
            " WHERE ev.session = ? AND ev.pinned = 1 AND ev.archived = 0"
            "   AND ent.merged_into IS NULL AND ent.type = 'person'"
            "   AND NOT EXISTS (SELECT 1 FROM card_traits t"
            "                   WHERE t.entity_id = ent.id AND t.valid_to IS NULL)"
            " GROUP BY ent.id ORDER BY mentions DESC LIMIT 50",
            (session,)).fetchall()]

        # ③ 半信半疑的特征：置信度低 + 很久没被新证据更新
        out["trait"] = [dict(r) for r in self.conn.execute(
            "SELECT t.id AS id, t.trait AS trait, t.confidence AS confidence,"
            " coalesce(t.updated_at, t.valid_from, 0) AS ts,"
            " ent.canonical AS canonical"
            " FROM card_traits t JOIN entities ent ON ent.id = t.entity_id"
            " WHERE ent.session = ? AND ent.merged_into IS NULL"
            "   AND t.valid_to IS NULL AND t.confidence < ?"
            "   AND coalesce(t.updated_at, t.valid_from, 0) <= ?"
            " ORDER BY t.confidence ASC LIMIT 50",
            (session, weak_confidence, now - trait_days * 86400)).fetchall()]

        # ④ 失效了却没有新值：老地址、老公司、老手机号——这类"空着"
        #    比"记错了"更危险，因为下游会拿旧值当现值用
        out["fact"] = [dict(r) for r in self.conn.execute(
            "SELECT f.id AS id, f.key AS key, f.value AS value,"
            " f.valid_to AS valid_to, coalesce(ent.canonical, '') AS label"
            " FROM facts f LEFT JOIN entities ent ON ent.id = f.entity_id"
            " WHERE f.session = ? AND f.valid_to IS NOT NULL"
            "   AND f.valid_to BETWEEN ? AND ?"
            "   AND NOT EXISTS (SELECT 1 FROM facts g"
            "                   WHERE g.session = f.session AND g.key = f.key"
            "                     AND g.entity_id IS f.entity_id"
            "                     AND g.valid_to IS NULL)"
            " ORDER BY f.valid_to DESC LIMIT 50",
            (session, now - fact_days * 86400, now)).fetchall()]

        return out


    def get_affect(self, session: str) -> Affect | None:
        row = self.conn.execute(
            "SELECT * FROM affect WHERE session = ?", (session,)
        ).fetchone()
        return Affect.from_row(row) if row else None

    def upsert_affect(self, session: str, *, updated: int | None = None,
                      **values: float) -> Affect:
        """updated 默认墙钟，但 persist 必须显式传对话时刻（ingest）——
        回填三个月前的历史对话时，情绪的时间轴要跟着对话走，不能跟着
        "现在"走（M17 时间基准的同一课）。"""
        stamp = updated if updated is not None else _now()
        exist = self.get_affect(session)
        if exist is None:
            data = {k: values.get(k, getattr(Affect(session=session, updated=0), k))
                    for k in ("joy", "sadness", "anger", "fear", "disgust", "surprise")}
            with self.tx():
                self.conn.execute(
                    "INSERT INTO affect(session, joy, sadness, anger, fear, disgust,"
                    " surprise, updated) VALUES (?,?,?,?,?,?,?,?)",
                    (session, data["joy"], data["sadness"], data["anger"],
                     data["fear"], data["disgust"], data["surprise"], stamp),
                )
        else:
            sets = ", ".join(f"{k} = ?" for k in values)
            if sets:
                self.conn.execute(
                    f"UPDATE affect SET {sets}, updated = ? WHERE session = ?",
                    (*values.values(), stamp, session),
                )
        return self.get_affect(session)  # type: ignore[return-value]

    # ------------------------------------------------------------------ ledger
    def add_ledger(self, *, session: str, action: str, predicted: float = 0.0,
                   action_id: str | None = None, kind: str = "",
                   ts: int | None = None) -> str:
        """登记一条自主动作的预期（M23.1）。

        `ts` 可传：回填历史对话时"动作发生在哪一刻"要用对话时刻，
        用墙钟会把整条账簿的时间轴平移到今天，而 3 天过期线是按这里算的。
        """
        aid = action_id or uuid.uuid4().hex
        with self.tx():
            self.conn.execute(
                "INSERT INTO ledger(action_id, session, action, action_kind, predicted, ts)"
                " VALUES (?,?,?,?,?,?)",
                (aid, session, action, kind or "", predicted, ts or _now()),
            )
        return aid

