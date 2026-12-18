"""Store 会话状态、账本结算与对话原文轮次。"""

from __future__ import annotations

from typing import Any, Sequence

from .models import Event, LedgerEntry, Turn
from .store_base import StoreError, _now

class StoreSessionsMixin:
    # ------------------------------------------------------------------ 会话状态
    def get_state(self, session: str, key: str, default: str = "") -> str:
        """会话级 KV。跨轮有效，跨会话无效。

        读不到返回 default 而不是抛：状态是"锦上添花"的东西，
        丢了最多是这一轮多检索一次，不该让整轮对话失败。
        """
        row = self.conn.execute(
            "SELECT value FROM session_state WHERE session = ? AND key = ?",
            (session, key),
        ).fetchone()
        return row["value"] if row else default

    def set_state(self, session: str, key: str, value: str) -> None:
        self._assert_writable()
        self.conn.execute(
            "INSERT INTO session_state(session, key, value, updated_at) "
            "VALUES (?,?,?,?) ON CONFLICT(session, key) DO UPDATE SET "
            "value = excluded.value, updated_at = excluded.updated_at",
            (session, key, value, _now()),
        )

    def open_ledger(self, session: str, within_seconds: int = 3 * 86400,
                    now: int | None = None) -> list[LedgerEntry]:
        """待结算的动作，只取窗口内的。窗口外的不返回——它们该被
        `expire_ledger` 标成 -1，而不是混进候选里让结算去猜。"""
        rows = self.conn.execute(
            "SELECT * FROM ledger WHERE session = ? AND settled = 0 AND ts >= ? "
            "ORDER BY ts DESC",
            (session, (now or _now()) - within_seconds),
        ).fetchall()
        return [LedgerEntry.from_row(r) for r in rows]

    def get_ledger(self, action_id: str) -> LedgerEntry | None:
        row = self.conn.execute(
            "SELECT * FROM ledger WHERE action_id = ?", (action_id,)
        ).fetchone()
        return LedgerEntry.from_row(row) if row else None

    def settle_ledger(self, action_id: str, actual: float,
                      now: int | None = None) -> float:
        row = self.conn.execute(
            "SELECT predicted, settled FROM ledger WHERE action_id = ?", (action_id,)
        ).fetchone()
        if row is None:
            raise StoreError(f"未知 action_id: {action_id}")
        if int(row["settled"]) != 0:
            # 已结算/已作废的不许二次结算：同一个 action 被骂两次会算两遍 RPE，
            # 懊悔记忆也跟着重复生成。"只结算 1 条"是手册 M23.2 的硬要求。
            raise StoreError(f"action 已结算: {action_id}")
        rpe = actual - float(row["predicted"])
        with self.tx():
            self.conn.execute(
                "UPDATE ledger SET actual = ?, rpe = ?, settled = 1, settled_at = ?"
                " WHERE action_id = ?",
                (actual, rpe, now or _now(), action_id),
            )
        return rpe

    def expire_ledger(self, session: str, *, within_seconds: int = 3 * 86400,
                      now: int | None = None) -> list[str]:
        """超过窗口还没等到反馈的，标成 settled=-1（过期作废，不猜）。

        为什么"不猜"：把三天前的动作按今天的情绪结算，等于给自己编一段
        从来没发生过的教训。账簿宁可留空账，也不能记假账。
        返回被作废的 action_id，调用方用不着，测试要用。
        """
        cutoff = (now or _now()) - within_seconds
        rows = self.conn.execute(
            "SELECT action_id FROM ledger WHERE session = ? AND settled = 0 AND ts < ?",
            (session, cutoff),
        ).fetchall()
        ids = [r["action_id"] for r in rows]
        if ids:
            with self.tx():
                self.conn.executemany(
                    "UPDATE ledger SET settled = -1, settled_at = ? WHERE action_id = ?",
                    [((now or _now()), aid) for aid in ids],
                )
        return ids

    def ledger_stats(self, session: str = "", settled_only: bool = True) -> dict[str, Any]:
        """账簿体检：笔数 / 平均 RPE / 懊悔数。**只给 CLI 和测试看，不进 prompt。**"""
        cond = "WHERE session = ?" if session else "WHERE 1=1"
        args: list[Any] = [session] if session else []
        if settled_only:
            cond += " AND settled = 1"
        row = self.conn.execute(
            f"SELECT count(*) AS n, avg(rpe) AS avg_rpe,"
            f" sum(CASE WHEN rpe <= -0.5 THEN 1 ELSE 0 END) AS regrets"
            f" FROM ledger {cond}", args).fetchone()
        open_n = self.conn.execute(
            "SELECT count(*) AS n FROM ledger WHERE settled = 0"
            + (" AND session = ?" if session else ""),
            ([session] if session else [])).fetchone()["n"]
        return {
            "settled": int(row["n"] or 0),
            "open": int(open_n or 0),
            "avg_rpe": float(row["avg_rpe"] or 0.0),
            "regrets": int(row["regrets"] or 0),
        }

    def regrets(self, session: str, *, keyword: str = "", limit: int = 5) -> list[Event]:
        """懊悔记忆，按动作类型定向取（M23.3）。

        `keyword` 是动作类型的中文词（"改文件"/"发消息"），懊悔记忆的
        keywords 里必带它——手册 M23.3 第 3 条。这里不走 L2 检索：
        L2 回答的是"这句话让我想起什么"，懊悔要回答的是"我要做这类
        动作了，以前栽过吗"——问题不同，用关键词打分去近似只会把
        不相干的懊悔捞上来。
        """
        sql = ("SELECT * FROM events WHERE session = ? AND kind = 'regret'"
               " AND archived = 0")
        args: list[Any] = [session]
        if keyword:
            sql += " AND keywords LIKE ?"
            args.append(f"%{keyword}%")
        sql += " ORDER BY weight DESC, event_time DESC LIMIT ?"
        args.append(limit)
        return [Event.from_row(r) for r in self.conn.execute(sql, args).fetchall()]

    # ------------------------------------------------------------------ turns
    def add_turn(self, *, session: str, role: str, content: str,
                 partial: int = 0, ts: int | None = None) -> int:
        ts = ts or _now()
        with self.tx():
            row = self.conn.execute(
                "SELECT coalesce(max(idx), -1) + 1 AS n FROM turns WHERE session = ?",
                (session,),
            ).fetchone()
            idx = int(row["n"])
            self.conn.execute(
                "INSERT INTO turns(session, idx, role, content, ts, partial)"
                " VALUES (?,?,?,?,?,?)",
                (session, idx, role, content, ts, partial),
            )
        return idx

    def add_turns(self, session: str, items: Sequence[tuple[str, str, int]],
                  ts: int | None = None) -> list[int]:
        """一次事务写多条 turn，idx 连续。

        items: [(role, content, partial), ...]

        为什么必须批量：一轮 = user + assistant 两条。分两次调 add_turn，
        中间若有并发请求插进来，idx 就会交叉（u2 出现在 a1 之前），
        切片时窗口边界会错位。一个事务里取 max+1 再连续插入，是唯一稳妥的写法。
        """
        if not items:
            return []
        ts = ts or _now()
        with self.tx():
            row = self.conn.execute(
                "SELECT coalesce(max(idx), -1) + 1 AS n FROM turns WHERE session = ?",
                (session,),
            ).fetchone()
            start = int(row["n"])
            idxs = list(range(start, start + len(items)))
            self.conn.executemany(
                "INSERT INTO turns(session, idx, role, content, ts, partial)"
                " VALUES (?,?,?,?,?,?)",
                [(session, i, role, content, ts, partial)
                 for i, (role, content, partial) in zip(idxs, items)],
            )
        return idxs

    def get_turns(self, session: str, limit: int = 100) -> list[Turn]:
        rows = self.conn.execute(
            "SELECT * FROM turns WHERE session = ? ORDER BY idx DESC LIMIT ?",
            (session, limit),
        ).fetchall()
        return [Turn.from_row(r) for r in reversed(rows)]

    def last_user_turn(self, session: str) -> int | None:
        """用户最后一次说话的墙钟时刻。好奇发言前要用它判断
        "现在是不是正在聊"——用户刚说完话，AI 在回复里顺手问就行，
        不需要在后台另开一句。"""
        row = self.conn.execute(
            "SELECT max(ts) AS ts FROM turns WHERE session = ? AND role = 'user'",
            (session,)).fetchone()
        ts = row["ts"] if row else None
        return int(ts) if ts is not None else None

    def pending_turns(self, session: str, limit: int = 500) -> list[Turn]:
        """尚未被抽取窗口消费的 turn，按时间正序。

        正序很重要：切片是从旧到新切的，倒序会让窗口边界落在错误的位置。
        """
        rows = self.conn.execute(
            "SELECT * FROM turns WHERE session = ? AND extracted_at IS NULL"
            " ORDER BY idx ASC LIMIT ?",
            (session, limit),
        ).fetchall()
        return [Turn.from_row(r) for r in rows]

    def mark_turns_extracted(self, session: str, upto_idx: int) -> int:
        with self.tx():
            cur = self.conn.execute(
                "UPDATE turns SET extracted_at = ? WHERE session = ? "
                "AND idx <= ? AND extracted_at IS NULL",
                (_now(), session, upto_idx),
            )
        return cur.rowcount

    def list_sessions(self) -> list[str]:
        """turns 里出现过的所有 session。CLI 的 `extract` 不带 --session 时用它。"""
        rows = self.conn.execute(
            "SELECT DISTINCT session FROM turns ORDER BY session").fetchall()
        return [str(r[0]) for r in rows]

    def active_sessions(self, *, since: int, limit: int = 20) -> list[str]:
        """最近还在说话的会话。好奇只去"有人的房间"里准备问题：
        给一年前的会话攒一堆问题，纯属浪费队列。"""
        rows = self.conn.execute(
            "SELECT session, max(ts) AS ts FROM turns GROUP BY session"
            " HAVING max(ts) >= ? ORDER BY ts DESC LIMIT ?",
            (since, limit)).fetchall()
        return [str(r["session"]) for r in rows]

    def affect_sessions(self) -> list[str]:
        """有情绪行的会话。和 list_sessions（turns 里的）取并集才是全集：
        对话可能被清过，情绪还在；也可能刚建还没写过情绪。"""
        rows = self.conn.execute(
            "SELECT DISTINCT session FROM affect").fetchall()
        return [str(r[0]) for r in rows]

    def event_sessions(self) -> list[str]:
        """events 里出现过数据的 session。

        **和 `list_sessions()` 不是一回事**：那个查的是 `turns`（还没抽取的原文），
        巩固要的是 `events`（已经抽出来的记忆）。用错的话，一个"turn 已抽完
        但 turns 行被清理过"的库会显示"没有会话"，而里面明明有一万条记忆。
        """
        rows = self.conn.execute(
            "SELECT DISTINCT session FROM events ORDER BY session").fetchall()
        return [str(r[0]) for r in rows]

    def pending_turn_count(self, session: str) -> int:
        """未抽取的 turn 条数。

        代理每轮结账后都要问一次"攒够没有"。用 count(*) 而不是把
        500 条 content 全读出来再 len()——后者每轮多搬几十 KB 垃圾。
        """
        row = self.conn.execute(
            "SELECT count(*) FROM turns WHERE session = ? AND extracted_at IS NULL",
            (session,),
        ).fetchone()
        return int(row[0])

    def active_facts_by_value(self, session: str, value: str) -> list[tuple[str, str]]:
        """按"值"反查当前有效的事实（被动纠正用：用户说"不是上海，是北京"）。

        只返回 (key, value)，不返回整行——调用方只需要知道改哪个槽。
        """
        rows = self.conn.execute(
            "SELECT key, value FROM facts WHERE session = ? AND valid_to IS NULL "
            "AND trim(value) = ?", (session, value.strip()),
        ).fetchall()
        return [(str(r[0]), str(r[1])) for r in rows]

    def last_turn(self, session: str):
        """同一会话最后一条 turn（role, content）；没有就 None。"""
        row = self.conn.execute(
            "SELECT role, content FROM turns WHERE session = ? ORDER BY idx DESC LIMIT 1",
            (session,),
        ).fetchone()
        return (str(row[0]), str(row[1])) if row else None

    def last_turn_idx(self, session: str) -> int:
        """这个会话最后一条 turn 的 idx；没有就是 -1。"""
        row = self.conn.execute(
            "SELECT max(idx) FROM turns WHERE session = ?", (session,)).fetchone()
        return int(row[0]) if row and row[0] is not None else -1

    def list_turn_sessions(self) -> list[str]:
        """有对话记录的会话列表（摘要补建用）。"""
        rows = self.conn.execute(
            "SELECT DISTINCT session FROM turns ORDER BY session").fetchall()
        return [str(r[0]) for r in rows]

    def extracted_turn_count(self, session: str) -> int:
        """这个会话已经抽过的 turn 条数（0 = 还没抽过）。"""
        row = self.conn.execute(
            "SELECT count(*) FROM turns WHERE session = ? AND extracted_at IS NOT NULL",
            (session,),
        ).fetchone()
        return int(row[0])

