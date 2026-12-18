"""好奇心结构性缺口采集与队列构建（M25）。"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from .doubt import trigram_similarity
from .store import fact_keys

# 缺口的"过期尺度"：用来把"多久没管了"折算成 0~1 的紧迫度。
# 尺度不同是因为四类缺口坏得速度不一样：一个过期疑问放一周就凉了，
# 一条错的角色卡放两个月也只是"略有偏差"。
KIND_WINDOW_DAYS = {"doubt": 7.0, "entity": 30.0, "trait": 60.0, "fact": 14.0}

# 缺口的底价：这条缺口就算刚出现，问出来也值不值。
# 失效事实最贵（下游会把旧地址当现值用），半信半疑的角色卡最便宜
# （记错一句性格，最多是不懂他）。
KIND_IMPACT = {"entity": 0.75, "trait": 0.45, "fact": 0.70}

# 新颖度的地板：问过三次以上的缺口不再归零，而是压到 0.25。
# 归零会让"问过但没答上"的缺口永远沉底——那正是最该再问一次的。
NOVELTY_FLOOR = 0.25

# 去重阈值（trigram）。同一个缺口换个说法就能再问一遍的话，
# "只问一次"就成了摆设。
DEDUPE_SIM = 0.80

# 接话的"时间证据"：问题刚说完三分钟内用户就开口，就算接了这个话头，
# 哪怕字面上一句都对不上（"嗯对""差不多吧"）。纯字面匹配会让这类
# 简短回应全被记成"没接"，两次之后 AI 就白闭嘴三天。
ANSWER_GRACE = 180


@dataclass(frozen=True)
class Gap:
    """一条"想问点什么"的候选。"""

    kind: str           # doubt / entity / trait / fact
    ref: str            # 来源行，如 doubt:12
    question: str
    impact: float
    urgency: float
    novelty: float
    detail: str = ""    # 给 CLI 看的"为什么问这个"

    @property
    def priority(self) -> float:
        return round(self.impact * self.urgency * self.novelty, 3)

    def why(self) -> str:
        return (f"impact {self.impact:.2f} × urgency {self.urgency:.2f}"
                f" × novelty {self.novelty:.2f}")


# ------------------------------------------------------------------ 打分
def _urgency(age_seconds: float, kind: str) -> float:
    """0.15 起步，按缺口尺度线性涨到 1。

    起步不给 0：刚出现的缺口也该有一点紧迫度，否则它要等一周才排得上
    队；也不给 1：刚冒头的事不该压过搁置了一个月的事。
    """
    window = KIND_WINDOW_DAYS.get(kind, 30.0) * 86400
    return round(min(1.0, 0.15 + max(0.0, age_seconds) / window), 3)


def _novelty(times: int) -> float:
    return max(NOVELTY_FLOOR, round(0.5 ** max(0, int(times)), 3))


def _ccfg(cfg: Any) -> Any:
    """取 curiosity 配置段。cfg=None（测试常用）时用代码里的默认值，
    而不是"没有配置所以全关"——后者会让 `Quota` 在测试里静默变成
    "额度 0、不静默"，行为与线上完全两样。"""
    section = getattr(cfg, "curiosity", None)
    if section is not None:
        return section
    from ..config import CuriosityCfg
    return CuriosityCfg()


def _clip(text: str, limit: int = 40) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= limit else t[:limit] + "…"


def _as_question(text: str) -> str:
    t = (text or "").strip()
    if not t:
        return ""
    return t if t.endswith(("？", "?", "。", "！", "!")) else t + "？"


# ------------------------------------------------------------------ 四类缺口
def _doubt_gaps(rows: list[dict], now: int, times: dict[str, int]) -> list[Gap]:
    out = []
    for r in rows:
        ref = f"doubt:{r['id']}"
        age = now - int(r["expires"])
        out.append(Gap(
            kind="doubt", ref=ref,
            question=_as_question(str(r["question"])),
            impact=round(float(r["impact"] or 0.5), 3),
            urgency=_urgency(age, "doubt"),
            # 疑问在对话里可能已经被问过（asked_count），那条通道的
            # 失败经验必须算进来：问过两遍没人答，第三遍换成半夜主动
            # 开口，也只是换个地方招人烦。
            novelty=_novelty(times.get(ref, 0) + int(r["asked_count"] or 0)),
            detail=f"过期 {max(0, age) // 86400} 天未解",
        ))
    return out


def _entity_gaps(rows: list[dict], now: int, times: dict[str, int]) -> list[Gap]:
    out = []
    for r in rows:
        ref = f"entity:{r['id']}"
        last = int(r["last_event"] or r["last_seen"] or now)
        out.append(Gap(
            kind="entity", ref=ref,
            question=f"{r['canonical']}最近怎么样了？",
            impact=KIND_IMPACT["entity"],
            urgency=_urgency(now - last, "entity"),
            novelty=_novelty(times.get(ref, 0)),
            detail=f"你钉住的事里提过 {int(r['mentions'])} 次，角色卡是空的",
        ))
    return out


def _trait_gaps(rows: list[dict], now: int, times: dict[str, int]) -> list[Gap]:
    out = []
    for r in rows:
        ref = f"trait:{r['id']}"
        name = str(r["canonical"] or "他")
        out.append(Gap(
            kind="trait", ref=ref,
            question=f"我记得{name}{_clip(str(r['trait']), 18)}，还准吗？",
            # 越不确定越值得问：置信度 0.2 的推断，问一句就能扶正
            impact=round(min(0.90, KIND_IMPACT["trait"] + (0.5 - float(r["confidence"]))), 3),
            urgency=_urgency(now - int(r["ts"] or 0), "trait"),
            novelty=_novelty(times.get(ref, 0)),
            detail=f"置信度 {float(r['confidence']):.2f}，"
                   f"{(now - int(r['ts'] or now)) // 86400} 天没更新",
        ))
    return out


def _fact_gaps(rows: list[dict], now: int, times: dict[str, int]) -> list[Gap]:
    """失效事实。

    `key` 存的是英文正名（city / employer），问人的时候必须换成人话
    （居住城市 / 工作单位）——"你之前说 city 是杭州"这种句子一张嘴
    就暴露了它是从数据库里念出来的。
    """
    table = fact_keys()
    out = []
    for r in rows:
        ref = f"fact:{r['id']}"
        k = table.get(str(r["key"]))
        name = k.cn if k is not None else str(r["key"])
        out.append(Gap(
            kind="fact", ref=ref,
            question=f"你之前说{name}是「{_clip(str(r['value']), 12)}」，现在还是吗？",
            impact=KIND_IMPACT["fact"],
            urgency=_urgency(now - int(r["valid_to"] or now), "fact"),
            novelty=_novelty(times.get(ref, 0)),
            detail=f"{r['label'] or '你'}的{name}已失效，且没有新值",
        ))
    return out


def collect_gaps(store: Any, session: str, *, now: int | None = None,
                 cfg: Any = None) -> list[Gap]:
    """四类缺口 → Gap 列表（未排序、未去重）。零 token。"""
    now = now if now is not None else int(time.time())
    ccfg = _ccfg(cfg)
    stale_days = int(getattr(ccfg, "stale_days", 30))
    refractory = int(getattr(ccfg, "refractory_days", 3)) * 86400

    rows = store.curiosity_gaps(session, now=now, stale_days=stale_days,
                                trait_days=stale_days, fact_days=stale_days)
    hist = store.recent_curiosity_refs(session, since=now - 120 * 86400)

    times: dict[str, int] = {}
    recent_refs: set[str] = set()
    recent_qs: list[str] = []
    for ref, q, created in hist:
        times[ref] = times.get(ref, 0) + 1
        if created >= now - refractory:
            recent_refs.add(ref)
            recent_qs.append(q)

    gaps: list[Gap] = []
    for build, key in ((_doubt_gaps, "doubt"), (_entity_gaps, "entity"),
                       (_trait_gaps, "trait"), (_fact_gaps, "fact")):
        for g in build(rows.get(key, []), now, times):
            if g.ref in recent_refs:
                continue        # 刚问过同一个缺口，换下一个
            if not g.question:
                continue
            if any(trigram_similarity(g.question, q) > DEDUPE_SIM for q in recent_qs):
                continue        # 换个说法的同一件事，也算问过
            gaps.append(g)
    return gaps


def build_queue(store: Any, session: str, *, now: int | None = None,
                cfg: Any = None, limit: int | None = None) -> list[Gap]:
    """按 priority 排序、按问题相似度再去一次重，取前 limit 条。"""
    ccfg = _ccfg(cfg)
    limit = int(limit or getattr(ccfg, "queue_size", 5))
    gaps = collect_gaps(store, session, now=now, cfg=cfg)
    gaps.sort(key=lambda g: (-g.priority, g.kind, g.ref))
    out: list[Gap] = []
    for g in gaps:
        if any(trigram_similarity(g.question, k.question) > DEDUPE_SIM for k in out):
            continue
        out.append(g)
        if len(out) >= limit:
            break
    return out
