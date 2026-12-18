"""M25 好奇机制：从记忆的缺口里长出问题——只长问题，不长动作。

三层约束，缺一不可：

  1. **问什么**由 SQL 决定（四类结构性缺口），不由模型即兴发挥。
     模型不知道自己不知道什么，它只会顺着上一句话编；真正的缺口
     是库里的空位：一行过期没解、一个人只有名字、一条事实失效了
     却没有新值。这些只有 SQL 看得见。
  2. **什么时候问**由 Quota 决定：额度 / 静默时段 / 冷遇 / 不打断。
  3. **问的时候**没有写权限（M25.3 的 explore_mode）。

一句话：好奇负责产生问题，动手永远要用户点头。
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Iterator
from zoneinfo import ZoneInfo

from ..log import get_logger
from .doubt import answer_overlap, trigram_similarity
from .store import fact_keys

log = get_logger("curiosity")
from .curiosity_gaps import (
    ANSWER_GRACE, DEDUPE_SIM, KIND_IMPACT, KIND_WINDOW_DAYS, NOVELTY_FLOOR,
    Gap, _as_question, _ccfg, _clip, _doubt_gaps, _entity_gaps,
    _fact_gaps, _novelty, _trait_gaps, _urgency, build_queue, collect_gaps,
)

# ------------------------------------------------------------------ 额度
class Quota:
    """什么时候可以开口。四条规矩，缺一条就会变成话痨。"""

    def __init__(self, store: Any, cfg: Any = None, *, tz: str | None = None,
                 wall: Callable[[], float] | None = None):
        ccfg = _ccfg(cfg)
        self.store = store
        self.daily = int(getattr(ccfg, "daily_quota", 3))
        qh = list(getattr(ccfg, "quiet_hours", None) or [])
        self.quiet: tuple[int, int] | None = (
            (int(qh[0]), int(qh[1])) if len(qh) == 2 else None)
        self.busy_minutes = int(getattr(ccfg, "busy_minutes", 30))
        self.response_seconds = int(getattr(ccfg, "response_hours", 24)) * 3600
        self.tz = tz or getattr(cfg, "timezone", "Asia/Shanghai") or "Asia/Shanghai"
        self.wall = wall or time.time

    # ---- 自然日
    def day(self, now: int | float | None = None) -> str:
        ts = int(now if now is not None else self.wall())
        return datetime.fromtimestamp(ts, ZoneInfo(self.tz)).strftime("%Y-%m-%d")

    def day_bounds(self, now: int | float | None = None) -> tuple[int, int]:
        ts = int(now if now is not None else self.wall())
        dt = datetime.fromtimestamp(ts, ZoneInfo(self.tz))
        start = dt.replace(hour=0, minute=0, second=0, microsecond=0)
        return int(start.timestamp()), int(start.timestamp()) + 86400

    def used(self, now: int | None = None) -> int:
        """今天一共说了几次。**跨会话计数**：额度是"这个人一天被主动
        搭话几次"，不是"每个会话各几次"——三个会话各问三次，还是九次。"""
        s, e = self.day_bounds(now)
        return self.store.count_curiosity_spoken(since=s, until=e)

    def left(self, now: int | None = None) -> int:
        return max(0, self.daily - self.used(now))

    # ---- 静默时段
    def in_quiet(self, now: int | None = None) -> bool:
        if self.quiet is None:
            return False
        start, end = self.quiet
        if start == end:
            return False
        hour = datetime.fromtimestamp(
            int(now if now is not None else self.wall()), ZoneInfo(self.tz)).hour
        if start < end:
            return start <= hour < end
        return hour >= start or hour < end

    # ---- 正在聊
    def busy(self, session: str, now: int | None = None) -> bool:
        ts = int(now if now is not None else self.wall())
        last = self.store.last_user_turn(session)
        return last is not None and 0 <= ts - last < self.busy_minutes * 60

    # ---- 冷遇
    def snooze_key(self, now: int | None = None) -> str:
        return f"cur:snooze:{self.day(now)}"

    def snoozed(self, session: str, now: int | None = None) -> bool:
        return self.store.get_state(session, self.snooze_key(now), "") == "1"

    def snooze(self, session: str, now: int | None = None) -> None:
        self.store.set_state(session, self.snooze_key(now), "1")

    def allow(self, session: str, now: int | None = None) -> tuple[bool, str]:
        """能不能开口 + 不能的理由。理由码要能被日志和测试辨认。"""
        if self.snoozed(session, now):
            return False, "snoozed"
        if self.left(now) <= 0:
            return False, "quota"
        if self.in_quiet(now):
            return False, "quiet"
        if self.busy(session, now):
            return False, "busy"
        return True, "ok"


# ------------------------------------------------------------------ 引擎
class Curiosity:
    """把"缺口 → 问题 → 说出口"串起来。tick 里 prepare，pack 里 take。"""

    def __init__(self, store: Any, cfg: Any = None, *, tz: str | None = None,
                 wall: Callable[[], float] | None = None,
                 sessions: Callable[[], list[str]] | None = None):
        self.store = store
        self.cfg = cfg
        self.quota = Quota(store, cfg, tz=tz, wall=wall)
        self.wall = wall or time.time
        self._sessions = sessions
        self.last: Gap | None = None
        ccfg = _ccfg(cfg)
        # 排队久了就作废：三天前想问的一句"你搬家了吗"，今天突然冒出来
        # 只会让人莫名其妙。
        self.pending_max_age = int(getattr(ccfg, "pending_hours", 6)) * 3600

    # ---- 会话集合
    def sessions(self, now: int | None = None) -> list[str]:
        if self._sessions is not None:
            return list(self._sessions())
        ts = int(now if now is not None else self.wall())
        return self.store.active_sessions(since=ts - 7 * 86400)

    # ---- 有没有一条还没落地的
    def outstanding(self, session: str, now: int) -> bool:
        """队列里有一条，或者刚问出去还没等到回应。

        不叠问是硬要求：连着三条"你最近怎么样"不是关心，是催债。
        """
        if self.store.pending_curiosity(session, limit=1,
                                        max_age=self.pending_max_age, now=now):
            return True
        for r in self.store.curiosity_rows(session, limit=3):
            if r.outcome == "spoken" and r.spoken_at \
                    and now - r.spoken_at < self.quota.response_seconds:
                return True
        return False

    # ---- 入队
    def prepare(self, session: str, now: int | None = None) -> Gap | None:
        """心跳里调：判断现在能不能开口，能就把一条问题放进队列。"""
        now = int(now if now is not None else self.wall())

        if self.store.gave_up_curiosity(session, streak=2, now=now):
            # 连着两次没被接话，今天就不说了。额度清零不是惩罚，
            # 是"他今天不想聊这个"——明天重新开始。
            self.quota.snooze(session, now)
            log.info("curiosity.cold_shoulder", extra={"fields": {"session": session}})
            return None

        ok, why = self.quota.allow(session, now)
        if not ok:
            return None
        if self.outstanding(session, now):
            return None

        queue = build_queue(self.store, session, now=now, cfg=self.cfg, limit=1)
        if not queue:
            return None
        g = queue[0]
        self.store.add_curiosity(
            session=session, question=g.question, gap_kind=g.kind,
            gap_ref=g.ref, impact=g.impact, urgency=g.urgency,
            novelty=g.novelty, priority=g.priority, now=now)
        self.last = g
        log.info("curiosity.queued", extra={"fields": {
            "session": session, "kind": g.kind, "priority": g.priority,
            "question": g.question[:30]}})
        return g

    # ---- 说出口
    def take(self, session: str, now: int | None = None) -> str | None:
        """打包时调：把队列头交出去。**这里才计额度**。

        入队不计、出口才计：静默时段和"正在聊"会让队列堆着问不出去的
        问题，把入队当发言的话，一晚上能记出几十次，额度当场失效。
        """
        now = int(now if now is not None else self.wall())
        if self.quota.in_quiet(now):
            return None
        if self.quota.left(now) <= 0:
            return None
        g = self.store.next_curiosity(session, max_age=self.pending_max_age, now=now)
        if g is None:
            return None
        if not self.store.mark_curiosity_spoken(g.id, now):
            return None
        log.info("curiosity.spoken", extra={"fields": {
            "session": session, "kind": g.gap_kind, "id": g.id}})
        return g.question

    # ---- 用户接话
    def note_user_turn(self, session: str, text: str,
                       now: int | None = None) -> bool:
        """用户开口了：如果他接的是那个话头，标 answered。

        判据用实义块覆盖率（M18.3 的老工具）而不是"说了话就算回应"：
        用户回一句"嗯"就当作他回应了追问，冷遇检测就永远归零。
        """
        now = int(now if now is not None else self.wall())
        for r in self.store.curiosity_rows(session, limit=5):
            if r.outcome != "spoken":
                continue
            fresh = r.spoken_at is not None and 0 <= now - r.spoken_at <= ANSWER_GRACE
            if fresh or answer_overlap(r.question, text) >= 0.25:
                self.store.mark_curiosity_answered(r.id, now)
                return True
            return False          # 只比最近一条，别把历史问题也算进来
        return False

    # ---- 心跳入口
    def tick(self, now: int | None = None) -> int:
        now = int(now if now is not None else self.wall())
        self.store.sweep_curiosity_ignored(window=self.quota.response_seconds, now=now)
        n = 0
        for s in self.sessions(now):
            if self.prepare(s, now) is not None:
                n += 1
        return n

    # ---- 统计
    def stats(self, session: str = "", now: int | None = None) -> dict[str, Any]:
        now = int(now if now is not None else self.wall())
        s, _ = self.quota.day_bounds(now)
        rows = self.store.curiosity_rows(session, limit=50, since=s)
        spoken = [r for r in rows if r.spoken_at]
        answered = [r for r in rows if r.outcome == "answered"]
        ignored = [r for r in rows if r.outcome == "ignored"]
        return {
            "day": self.quota.day(now),
            "used": self.quota.used(now),
            "quota": self.quota.daily,
            "pending": len([r for r in rows if r.outcome == "pending"]),
            "spoken": len(spoken),
            "answered": len(answered),
            "ignored": len(ignored),
            "queue": self.store.pending_curiosity(session or "_", limit=5, now=now)
            if session else [],
        }


# ------------------------------------------------------------------ 便捷入口
def speak(store: Any, session: str, *, now: int | None = None,
          cfg: Any = None, tz: str | None = None) -> str | None:
    """打包时调：有排队的问题、额度也够，就把它交出去。"""
    return Curiosity(store, cfg, tz=tz).take(session, now)


def note_user_turn(store: Any, session: str, text: str, *,
                   now: int | None = None, cfg: Any = None) -> bool:
    """用户开口时调：看他是不是接了我们上次那个话头。"""
    if not text:
        return False
    return Curiosity(store, cfg).note_user_turn(session, text, now)


# ------------------------------------------------------------------ 只读约束
WRITE_TOOLS = ("write_event", "write_fact", "write_trait", "edit_file",
               "send_message", "run_shell")
READ_TOOLS = ("recall", "search_archive")


def toolset(explore: bool = False) -> tuple[str, ...]:
    """探索模式的工具集：空的。

    不是"过滤掉写工具"，是一个都不给。过滤式白名单的漏洞在于名字——
    明天加一个 `append_note`，它不在黑名单里就漏过去了。
    """
    return () if explore else READ_TOOLS + WRITE_TOOLS


@contextmanager
def explore_scope(store: Any) -> Iterator[None]:
    """进入只读模式。期间任何写库操作直接 PermissionError。

    在 store.tx() 里拦，而不是在 curiosity 里拦：写路径一共 38 个方法，
    在调用侧逐个记得加守卫是不可能的；tx() 是它们共同的闸门。
    """
    prev = getattr(store, "explore_mode", False)
    store.explore_mode = True
    try:
        yield
    finally:
        store.explore_mode = prev


def run_explore(store: Any, question: str,
                call: Callable[..., Any], **kwargs: Any) -> Any:
    """在只读模式下跑一次探索。想动手的，出去问用户。"""
    with explore_scope(store):
        return call(question, tools=toolset(explore=True), **kwargs)


def propose_check(store: Any, session: str, question: str,
                  now: int | None = None) -> str:
    """想查点库外的东西 → 先问用户。落一条 doubt 留痕。

    **必须在进入 explore_scope 之前调**：只读模式里连这条记录都写不进去，
    这正是"想查先问、问完再动"的物理保证。
    """
    now = now if now is not None else int(time.time())
    store.add_doubt(session=session, question=_as_question(question),
                    context="curiosity:check", confidence=0.5,
                    impact=0.6, cost=0.3, now=now)
    return f"这个我得查一下才能答：{_as_question(question)}要我去看看吗？"


# ------------------------------------------------------------------ 展示
def format_queue(gaps: list[Gap], *, limit: int = 5) -> str:
    if not gaps:
        return "好奇队列是空的（要么没什么想问的，要么都问过了）"
    lines = []
    for i, g in enumerate(gaps[:limit], 1):
        lines.append(f"{i}. [{g.priority:.2f}] {g.question}")
        lines.append(f"   {g.kind} · {g.why()}" + (f" · {g.detail}" if g.detail else ""))
    return "\n".join(lines)


def format_stats(stats: dict[str, Any], rows: list[Any] | None = None) -> str:
    lines = [f"{stats.get('day', '')}　已开口 {stats.get('used', 0)}"
             f" / {stats.get('quota', 0)} 次"]
    lines.append(f"等机会 {stats.get('pending', 0)} 条 · 说了 {stats.get('spoken', 0)} 条"
                 f" · 接话 {stats.get('answered', 0)} 条"
                 f" · 没接 {stats.get('ignored', 0)} 条")
    for r in (rows or [])[:5]:
        mark = {"pending": "…", "spoken": "→", "answered": "✓",
                "ignored": "·"}.get(str(r.outcome), "?")
        lines.append(f"  {mark} [{r.priority:.2f}] {r.question}")
    if not rows:
        lines.append("  （还没有。它一般不说话。）")
    return "\n".join(lines)
