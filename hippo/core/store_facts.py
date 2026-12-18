"""Store 时间轴事实账本与存疑生命周期。"""

from __future__ import annotations

from typing import Any

from .facts import decide_fact
from .models import CardTrait, Doubt, Fact
from .schema import anchor_raw
from .store_base import FactWrite, _now, fact_keys, log

class StoreFactsMixin:
    # ------------------------------------------------------------------ facts
    def set_fact(
        self,
        *,
        session: str,
        key: str,
        value: str,
        entity_id: int | None = None,
        source_event: int | None = None,
        confidence: float = 0.6,
        when: int | None = None,
        label: str = "",
    ) -> "FactWrite":
        """写一条事实。返回 FactWrite（id / action / 判定理由）。

        M8 之前这个方法直接比字符串：值不同就判矛盾。于是
        `上海` / `上海市`、`字节` / `字节跳动` 每次都是一场"你搬家了？"。
        现在判定挪进 `facts.decide_fact`（纯函数，可单独测），
        这里只负责执行它给出的六种结局。
        """
        from .facts import Decision  # 避免循环导入时的类型解析开销

        table = fact_keys()
        canon = table.canonical(key)
        if canon is None:
            # 表外 key 一律不写。放行等于承认 key 可以无限长，
            # 而 key 一旦发散，"住哪"就会被拆成十个槽，每个都只有一条。
            log.info("fact.rejected_key", extra={"fields": {
                "key": str(key)[:24], "value": str(value)[:40]}})
            return FactWrite(None, "reject", Decision("reject", reason=f"key 不在词表：{key}"))

        k = table.get(canon)
        assert k is not None
        ts = when or _now()

        rows = self.conn.execute(
            "SELECT id, value FROM facts WHERE session = ? AND key = ? "
            "AND valid_to IS NULL AND entity_id IS ?",
            (session, canon, entity_id),
        ).fetchall()
        existing = [(int(r["id"]), str(r["value"])) for r in rows]

        if not label:
            label = "用户"
            if entity_id is not None:
                er = self.conn.execute(
                    "SELECT canonical FROM entities WHERE id = ?", (entity_id,)
                ).fetchone()
                if er:
                    label = str(er["canonical"])

        d = decide_fact(k, existing, value, confidence, label=label)

        with self.tx():
            if d.action == "reject":
                return FactWrite(None, "reject", d)

            if d.action == "doubt":
                # 不确定就不动 facts。问一句比悄悄改掉安全：
                # 改错了用户不会发现，问一句用户会纠正。
                self.add_doubt(session=session, question=d.question,
                               context=f"fact:{canon}", confidence=confidence)
                return FactWrite(None, "doubt", d)

            if d.action in ("same", "refine") and d.keep_id is not None:
                self.conn.execute(
                    "UPDATE facts SET value = ?, confidence = max(confidence, ?), "
                    "source_event = coalesce(?, source_event) WHERE id = ?",
                    (d.value, confidence, source_event, d.keep_id),
                )
                return FactWrite(d.keep_id, d.action, d)

            for fid in d.close_ids:
                # 旧值的开始时间可能比新值的开始还晚：新值带了"上个月"这种
                # 回溯线索，旧值没有，只能按写入时间估。这时"北京"的区间会变成
                # [11-05, 10-01) —— 结束早于开始，任何按时间点的查询都查不到它，
                # 用户问"我以前住哪"会得到"不知道"。
                #
                # 真相是：我们**知道它什么时候结束，不知道它什么时候开始**。
                # 用 0 表示"早于所有记录"，区间变成 [0, 10-01)，问去年 12 月能答对。
                self.conn.execute(
                    "UPDATE facts SET valid_from = 0, valid_to = ? "
                    "WHERE id = ? AND valid_to IS NULL AND valid_from >= ?",
                    (ts, fid, ts),
                )
                self.conn.execute(
                    "UPDATE facts SET valid_to = ? WHERE id = ? AND valid_to IS NULL",
                    (ts, fid),
                )

            # valid_from 用**事件发生时间**而不是写入时间：
            # "去年住在北京"必须记成去年的状态，否则"你什么时候搬的家"
            # 会答成"今天"——而今天只是我们抽到它的日子。
            cur = self.conn.execute(
                "INSERT INTO facts(session, entity_id, key, key_raw, value, card,"
                " valid_from, valid_to, source_event, confidence)"
                " VALUES (?,?,?,?,?,?,?,NULL,?,?)",
                (session, entity_id, canon, str(key)[:40], d.value, k.card,
                 ts, source_event, confidence),
            )
            return FactWrite(int(cur.lastrowid), d.action, d)

    def get_fact(
        self, session: str, key: str, *, entity_id: int | None = None,
        include_historical: bool = False, any_entity: bool = False,
    ) -> list[Fact]:
        """查当前（或全部）事实。

        `any_entity=True` 时不按实体过滤。默认按 entity_id 过滤，
        包括 entity_id 为 NULL 的情况——"用户本人的城市"和"老王的城市"
        是两个不同的槽，混在一起查会得到两条都 active 的矛盾结果。
        """
        canon = fact_keys().canonical(key) or key
        sql = "SELECT * FROM facts WHERE session = ? AND key = ?"
        params: list[Any] = [session, canon]
        if not any_entity:
            sql += " AND entity_id IS ?"
            params.append(entity_id)
        if not include_historical:
            sql += " AND valid_to IS NULL"
        rows = self.conn.execute(sql + " ORDER BY valid_from DESC, id DESC", tuple(params)).fetchall()
        return [Fact.from_row(r) for r in rows]

    def list_facts(self, session: str, *, include_historical: bool = True
                   ) -> list[tuple[Fact, str]]:
        """列出一个会话的全部事实，附带所属实体名。

        CLI 要显示"谁的事实"，但 Fact 只有 entity_id。让 CLI 自己去 JOIN
        会破坏"SQL 只有一个出口"——那条规矩不是洁癖，是为了让
        "哪些地方在写 facts"永远只有一个答案。
        """
        sql = ("SELECT f.*, e.canonical AS who FROM facts f "
               "LEFT JOIN entities e ON e.id = f.entity_id WHERE f.session = ?")
        if not include_historical:
            sql += " AND f.valid_to IS NULL"
        rows = self.conn.execute(sql + " ORDER BY f.key, f.valid_from DESC",
                                 (session,)).fetchall()
        return [(Fact.from_row(r), str(r["who"] or "")) for r in rows]

    def list_facts_cross(self, *, include_historical: bool = False,
                         limit: int = 200) -> list[tuple[Fact, str]]:
        """跨会话列事实（用户长期记忆层）。

        为什么需要：facts 原来按 session 查，新开会话等于"失忆"——
        但"我住杭州""我妈生日"这类不属于某一次对话，属于这个人。
        去重规则：同一 (实体, 槽) 只留 valid_from 最新的一条。
        """
        sql = ("SELECT f.*, e.canonical AS who FROM facts f "
               "LEFT JOIN entities e ON e.id = f.entity_id WHERE 1=1")
        if not include_historical:
            sql += " AND f.valid_to IS NULL"
        rows = self.conn.execute(sql + " ORDER BY f.valid_from DESC", ()).fetchall()
        seen: set[tuple] = set()
        out: list[tuple[Fact, str]] = []
        for row in rows:
            key = (row["entity_id"], row["key"])
            if key in seen:
                continue
            seen.add(key)
            out.append((Fact.from_row(row), str(row["who"] or "")))
            if len(out) >= limit:
                break
        return out

    def list_traits_cross(self, *, active_only: bool = True,
                          limit: int = 60) -> list[tuple[CardTrait, str]]:
        """跨会话列特征（角色卡层）。同一 (实体名, 特征) 只留一条。"""
        sql = ("SELECT t.*, e.canonical AS who FROM card_traits t "
               "LEFT JOIN entities e ON e.id = t.entity_id WHERE 1=1")
        if active_only:
            sql += " AND t.valid_to IS NULL"
        rows = self.conn.execute(sql + " ORDER BY t.id DESC", ()).fetchall()
        seen: set[tuple] = set()
        out: list[tuple[CardTrait, str]] = []
        for row in rows:
            key = (str(row["who"] or ""), str(row["trait"]))
            if key in seen:
                continue
            seen.add(key)
            out.append((CardTrait.from_row(row), str(row["who"] or "")))
            if len(out) >= limit:
                break
        return out

    def fact_as_of(
        self, session: str, key: str, ts: int, *, entity_id: int | None = None,
    ) -> Fact | None:
        """ts 那一刻，这个槽的值是什么。

        "你以前住哪"、"搬家之前公司在哪"——这类问题只能靠时间点查，
        不能靠 current。区间是左闭右开：`valid_from <= ts < valid_to`，
        因为 valid_to 恰好等于新值的 valid_from，用闭区间会让两段重叠，
        同一个时间点查出两个答案。
        """
        canon = fact_keys().canonical(key) or key
        row = self.conn.execute(
            "SELECT * FROM facts WHERE session = ? AND key = ? AND entity_id IS ? "
            "AND valid_from <= ? AND (valid_to IS NULL OR valid_to > ?) "
            "ORDER BY valid_from DESC, id DESC LIMIT 1",
            (session, canon, entity_id, ts, ts),
        ).fetchone()
        return Fact.from_row(row) if row else None

    # ------------------------------------------------------------------ doubts
    def add_doubt(
        self,
        *,
        session: str,
        question: str,
        context: str = "",
        confidence: float = 0.5,
        cost: float = 0.5,
        impact: float = 0.5,
        expire_days: int = 7,
        now: int | None = None,
    ) -> int:
        now = now if now is not None else _now()
        with self.tx():
            cur = self.conn.execute(
                "INSERT INTO doubts(session, question, context, confidence, cost, impact,"
                " created, expires) VALUES (?,?,?,?,?,?,?,?)",
                (session, question, context, confidence, cost, impact,
                 now, now + expire_days * 86400),
            )
        return int(cur.lastrowid)

    def active_doubts(self, session: str, limit: int = 50) -> list[Doubt]:
        rows = self.conn.execute(
            "SELECT * FROM doubts WHERE session = ? AND resolved = 0 AND expires > ? "
            "ORDER BY impact DESC, id DESC LIMIT ?",
            (session, _now(), limit),
        ).fetchall()
        return [Doubt.from_row(r) for r in rows]

    def resolve_doubt(self, doubt_id: int) -> bool:
        with self.tx():
            cur = self.conn.execute(
                "UPDATE doubts SET resolved = 1 WHERE id = ?", (doubt_id,)
            )
        return cur.rowcount > 0

    def mark_doubt_asked(self, doubt_id: int, turn: int) -> None:
        self._assert_writable()
        self.conn.execute(
            "UPDATE doubts SET asked_count = asked_count + 1, last_asked_turn = ? "
            "WHERE id = ?",
            (turn, doubt_id),
        )

    # ---- 以下四个方法服务 M18 doubt.py（全生命周期），保持 DAO 边界：
    # 存疑的策略判断放在 doubt.py，这里只做 SQL。M16 修 CLI 直接查 PRAGMA
    # 时已经确认过一次：绕过 DAO 的写法在测试里能过，在 schema 变更时必炸。
    def bump_doubt_impact(self, doubt_id: int, impact: float) -> None:
        """合并时提升已有条目的 impact（疑问被再次触发表明它更值得问）。

        只升不降：新的候选 impact 更低时不覆盖——已有条目已经等了几天，
        它的 impact 是被时间检验过的，不能被一句新抽取冲淡。
        """
        self._assert_writable()
        impact = max(0.0, min(1.0, float(impact)))
        self.conn.execute(
            "UPDATE doubts SET impact = MAX(impact, ?) WHERE id = ?",
            (impact, doubt_id),
        )

    def prune_doubts(self, session: str, keep: int = 20) -> int:
        """活跃 doubts 超 keep 时，淘汰 impact 最低的。返回淘汰条数。

        为什么删而不是 resolve：resolve 的语义是"答案有了"（M18.3 会
        据此写 fact），淘汰是"池子满了你排最后"。两者不能混。
        """
        keep = max(0, int(keep))
        with self.tx():
            cur = self.conn.execute(
                "DELETE FROM doubts WHERE session = ? AND resolved = 0 AND id IN ("
                "  SELECT id FROM doubts WHERE session = ? AND resolved = 0"
                "  ORDER BY impact ASC, id ASC LIMIT MAX(("
                "    SELECT COUNT(*) FROM doubts WHERE session = ? AND resolved = 0"
                "  ) - ?, 0))",
                (session, session, session, keep),
            )
        return cur.rowcount

    def expired_doubts(self, *, session: str = "", now_ts: int | None = None,
                       limit: int = 100) -> list[Doubt]:
        """过期且未 resolve、未转换的 doubts（M18.3 扫描用）。

        resolved 的不返回：答案已经有了，转成"没搞清楚"是撒谎。
        """
        now = now_ts if now_ts is not None else _now()
        sql = ("SELECT * FROM doubts WHERE resolved = 0 AND converted = 0 "
               "AND expires <= ?{cond} ORDER BY expires ASC LIMIT ?")
        args: list = [now]
        if session:
            sql = sql.format(cond=" AND session = ? ")
            args.append(session)
        else:
            sql = sql.format(cond="")
        args.append(limit)
        rows = self.conn.execute(sql, args).fetchall()
        return [Doubt.from_row(r) for r in rows]

    def mark_doubt_converted(self, doubt_id: int) -> None:
        with self.tx():
            self.conn.execute(
                "UPDATE doubts SET converted = 1 WHERE id = ?", (doubt_id,)
            )

    def recent_resolved_doubts(self, session: str, *,
                               days: int = 30) -> list[Doubt]:
        """最近 N 天内被 resolved 的 doubts（M18.1 防重复入库用）。

        为什么 filter 也要看已关闭的：问过且已回答的问题，换了个
        问法再次出现时不该变成新疑问——答案就在 facts 里，再问就是
        装傻。只回看 N 天，太老的关闭记录没有比对价值。
        """
        now = _now()
        rows = self.conn.execute(
            "SELECT * FROM doubts WHERE session = ? AND resolved = 1 "
            "AND expires > ? ORDER BY id DESC LIMIT 50",
            (session, now - days * 86400),
        ).fetchall()
        return [Doubt.from_row(r) for r in rows]

