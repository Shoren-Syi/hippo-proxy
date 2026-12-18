"""抽取结果入库辅助结构与降级写入（M5.3）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Sequence
from zoneinfo import ZoneInfo

from ..log import get_logger
from .keywords import clean_keywords
from .ledger import settle as settle_ledger
from .store import Store
from .timeparse import cn_int
from .turns import Window

log = get_logger("persist")

# 用户自己。facts/traits 里说"我"的时候挂到它上面。
SELF = "用户"

# 情绪六维的合法键（和 affect 表的列一一对应）
_MOODS = ("joy", "sadness", "anger", "fear", "disgust", "surprise")

# M18.1：每 session 活跃 doubts 上限。config.doubts.max_active 的默认值，
# persist 拿不到 cfg 时兜底用。
MAX_ACTIVE_DOUBTS = 20


@dataclass
class PersistStats:
    """入库结果。字段全是为了写进 extract_runs 和日志。"""

    event_ids: list[int] = field(default_factory=list)
    entities_new: int = 0
    entities_hit: int = 0
    facts: int = 0                   # 实际写入（insert/refine/replace）
    facts_same: int = 0              # 只是又确认了一次，没有新信息
    facts_replaced: int = 0          # 真的改了值（用户说"我搬家了"）
    facts_doubted: int = 0           # 低置信度冲突，转成疑问
    facts_rejected: int = 0          # key 不在词表
    traits: int = 0
    traits_dropped: int = 0          # evidence 全被丢弃 → 无证据，不落库
    plans: int = 0
    plans_dropped: int = 0           # due_hint 解析不出来
    doubts: int = 0
    doubts_seen: int = 0             # M18.1：模型报上来的疑问总数
    doubts_filtered: int = 0         # M18.1：质检滤掉/合并的条数
    doubts_resolved: int = 0         # M18.3：用户自己回答关闭的疑问
    verbatim_fail: int = 0           # raw 锚定失败
    events_dup: int = 0              # 和最近事件重复、被跳过的条数
    events_merged: int = 0           # 重复但带新信息、合并进旧事件的条数
    affect_changed: int = 0
    ledger_settled: int = 0          # M23.2：这一轮结算掉的自主动作
    ledger_regret: int = 0           # M23.3：其中写成懊悔记忆的
    kw_raw: int = 0                  # 模型给的关键词总数（清洗前）
    kw_kept: int = 0                 # 入库的
    kw_fallback: int = 0             # 清洗后为空、退回实体名的事件数

    def as_counts(self) -> dict[str, int]:
        return {
            "n_events": len(self.event_ids), "n_facts": self.facts,
            "n_traits": self.traits, "n_plans": self.plans,
            "n_doubts": self.doubts, "verbatim_fail": self.verbatim_fail,
        }


def user_text_of(window: Window) -> str:
    """锚定用的原文：只有用户说的话。

    不含 assistant，是为了让"AI 说的话"天然锚不上——
    这是规则 2（只有用户说的才进 events）的机器执行版，
    比在 prompt 里求模型遵守可靠得多。
    """
    return "\n".join(t.content for t in window.turns
                     if t.role == "user" and t.content.strip())


def _arousal_tier(arousal: float) -> tuple[int, float]:
    """按情绪强度粗分初始权重与层级。M14 会重算，这里只需要"不太离谱"。

    为什么用 arousal 而不是别的：吵架、告白、坏消息这类事如果一开始就进
    cold 层，衰减会把它冲掉，而它恰恰是最该被记住的。
    """
    a = max(0.0, min(1.0, arousal))
    w0 = round(0.40 + 0.50 * a, 3)
    return (1 if w0 >= 0.70 else 2), w0


def _self_age(store: Store, session: str, result: ExtractResult) -> int | None:
    """拿用户本人年龄，给人生阶段解析当锚。

    两条来源，优先本次抽取：用户这一轮刚说"我二十九了"，比库里三个月前的
    记录新。拿不到就问库。

    为什么值得多花这一次查询：`parse_time` 有锚时，"小时候"给的是
    9 年宽的区间（1999~2009）；没锚时为了盖住 22~40 岁的人，只能放宽到
    19 年（1994~2013）。搜"我小时候住的地方"时，前者能收窄一半。

    **拿不到就返回 None，不做默认假设**——默认年龄是猜的，猜的锚比没有锚
    更危险：它会让 `guessed=0` 掩盖"其实全靠猜"这件事。
    """
    for f in result.facts:
        if (f.key or "").strip().lower() in ("age", "年龄"):
            v = cn_int(str(f.value))
            if v and 0 < v < 120:
                return v
    try:
        for fact in store.get_fact(session, "age"):
            v = cn_int(str(fact.value))
            if v and 0 < v < 120:
                return v
    except Exception:                     # 查库失败不该阻断写入
        pass
    return None


def _settle_feedback(store: Store, session: str, result: ExtractResult,
                     ingest: int, stats: PersistStats) -> None:
    """M23.2：把"用户表扬/批评"结算到最近那次自主动作上。

    负反馈优先。一轮里既夸又骂（"这个不错，但你不该动我配置"），
    负的那半句才是学习信号——夸的那半句往往在客套，骂的那半句
    一定是真的踩到了。
    """
    neg = (getattr(result, "neg_feedback", "") or "").strip()
    pos = (getattr(result, "pos_feedback", "") or "").strip()
    if not neg and not pos:
        return
    text, actual = (neg, -1.0) if neg else (pos, 1.0)
    try:
        st = settle_ledger(store, session, text, actual, now=ingest)
    except Exception as exc:      # noqa: BLE001 - 结账失败不许影响记忆入库
        log.warning("ledger.settle_failed", extra={"fields": {
            "session": session, "err": repr(exc)}})
        return
    if st is None:
        return
    stats.ledger_settled += 1
    if st.regret_id:
        stats.ledger_regret += 1


def persist_degraded(
    store: Store,
    session: str,
    window: Window,
    *,
    tokens: Sequence[str] = (),
) -> int | None:
    """降级：抽取失败时，把窗口原文写成一条 cold 事件。

    **单独一个事务**，且必须能在"抽取彻底失败"的情况下工作。
    它存在的唯一意义是：原文永不丢。十年后你想回填记忆，原文还在。

    summary 留空是刻意的——用模型编的摘要冒充原文，比没有摘要更糟。
    """
    raw = window.text()
    if not raw.strip():
        return None
    ingest = window.turns[-1].ts if window.turns else 0
    try:
        return store.add_event(
            session=session, raw=raw, summary="",
            keywords=clean_keywords(list(tokens))[:8],
            event_time=ingest, ingest_time=ingest,
            tier=3, w0=0.15, weight=0.15, arousal=0.0,
            source="user", kind="raw", time_precision="day", time_guessed=1,
        )
    except Exception as exc:  # noqa: BLE001
        log.error("persist.degrade.failed", extra={"fields": {
            "session": session, "err": repr(exc)}})
        return None
