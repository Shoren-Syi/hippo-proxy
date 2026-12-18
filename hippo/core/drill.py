"""检索 L3 原话层（M11）。

L2 给的是摘要，一条 80 token 封顶。摘要能回答"你有没有搬过家"，回答不了
"你当时是怎么说的"。后者要的是原文，而原文贵——贵到必须**有理由才拉**。

## 三道闸门，缺一不下钻（手册 M11.1）

    1. 该事件排进 top-2        —— 排在后面的，用户根本没看它在说什么
    2. 用户在问细节 / 事件被钉住 —— 没人问细节时拉原文是纯浪费
    3. 剩余预算 ≥ 200           —— 拉了装不下，等于没拉

三条都过了才动。这不是保守，是**成本可控的唯一办法**：原话层一旦敞开，
每轮多 300~500 token，按 20 轮/天算就是 1 万 token/天，比抽取还贵。

## 为什么"问细节"要看疑问语境（与手册的一处差异）

手册给的是 5 个子串：怎么说的 / 原话 / 具体 / 细节 / 当时。直接子串匹配会
把陈述句当成提问：

    "当时我不在家"        —— 在陈述，不是要原话
    "具体地址我忘了"      —— 在陈述，不是要细节

这类误触发不会报错，只会让原文悄悄多拉一次。所以标了两档：

    强标记  原话/一字不差/怎么说的/说了什么/具体说 —— 命中即触发
    弱标记  具体/细节/当时/怎么说/详细            —— 要和疑问语境同时出现

疑问语境的判定是"这句话在问东西"：？/吗/呢/什么/哪/怎么/为什么/告诉我。
"告诉我原话"命中强标记，不需要疑问词；"具体地址我忘了"啥都不命中。

代价写在明处：**"当时"开头的陈述句现在不触发了**（原来会）。如果哪天用户
抱怨"我说了当时它也不看原文"，把 `当时` 提到强标记里就行，一行的事。

## 为什么 raw 截到 400 token 而不是全给

一条 raw 真给全，可能是 800 token 的一段对话。原话层的价值在前 400 token
（事件本身说完），后面的通常是对话的余波（"嗯""然后呢"）。截断点加 "…"，
让模型知道后面还有、但没给——它就会说"你当时大概是这么说的"，而不是
把半句话当完整信息用。

## 预算怎么算

`memory_tokens(600) - L2 已用`。L2 的 `memory_budget_ratio=0.6` 只约束 L2
自己（360），L3 吃剩下的 240。真机上 L2 通常只用 48~100 token（摘要短），
所以 L3 实得 500 上下，够一条 400 token 的原文。

**手册里 240 装不下两条 312 的数字不自洽**，本轮实测 raw 平均只有 ~50 token
（我们的 raw 是抽取器锚定后的单句，不是整段窗口），所以 max_raws=2 反而
用得上。见 R-11-Gate 第二节。
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .models import Event
from .rank import L2Result, MemoryItem, clip_tokens
from .turns import estimate_tokens

__all__ = [
    "DETAIL_STRONG", "DETAIL_WEAK", "DEPTHS",
    "DEPTH_KW", "DEPTH_SUMMARY", "DEPTH_RAW",
    "wants_detail", "format_event", "drill", "DrillResult", "SKIP_TEXT",
    "TOP_N", "RAW_MAX_TOKENS", "SUMMARY_MAX_TOKENS", "MIN_RAW_TAIL_TOKENS",
]
from .drill_format import (
    DEPTHS, DEPTH_KW, DEPTH_RAW, DEPTH_SUMMARY, DETAIL_STRONG, DETAIL_WEAK,
    KW_MAX, MIN_RAW_TAIL_TOKENS, MIN_SUMMARY_WITH_RAW, RAW_MAX_TOKENS,
    RAW_QUOTE_TOKENS, SUMMARY_MAX_TOKENS, TIER_BUDGET, TIER_COLD, TIER_HOT,
    TIER_WARM, TOP_N, _LABEL, _QUESTION, _SRC, _TIER_NAME, _TOKEN_SAFETY,
    _cut, _cut_real, _fmt_fuzzy, _fmt_time, _one_line, _pick_raw,
    _quote_escape, _real, _values_line, format_event, tier_name, wants_detail,
)

@dataclass
class DrillResult:
    """一次下钻的结果。`skipped` 带原因，是为了测试能断言"为什么没下钻"。"""

    drilled: list[MemoryItem] = field(default_factory=list)
    skipped: list[tuple[MemoryItem, str]] = field(default_factory=list)
    used: int = 0
    budget: int = 0
    detail: bool = False       # 这句话本身是不是在要细节

    @property
    def fired(self) -> bool:
        return bool(self.drilled)

    @property
    def rate_hint(self) -> str:
        if self.drilled:
            return "raw"
        return self.skipped[0][1] if self.skipped else "empty"


SKIP_TEXT = {
    "not_detail": "没问细节且没钉住",
    "degraded": "检索没命中，拉到的会是兜底结果",
    "max_raws": "已达 max_raws",
    "budget": "剩余预算不足",
    "no_raw": "无原文",
}


def drill(
    store: Any,
    res: L2Result,
    *,
    text: str = "",
    budget: int | None = None,
    tz: str = "Asia/Shanghai",
) -> DrillResult:
    """给 `res.items` 的前 2 条挂上原文（就地改 MemoryItem）。

    就地改而不是返回新对象：M13 装配时拿到的是同一份 items，
    如果这里返回副本，pack 那边要自己再对齐一次 id，多一处能错的地方。
    """
    cfg = getattr(store, "retrieve_cfg", None)
    max_raws = int(getattr(cfg, "max_raws", 2))
    raw_max = int(getattr(cfg, "raw_max_tokens", RAW_MAX_TOKENS))
    raw_min = int(getattr(cfg, "raw_min_budget", 200))
    pack_cfg = getattr(store, "pack_cfg", None)
    mem_tokens = int(getattr(pack_cfg, "memory_tokens", 600))

    if budget is None:
        # pinned 不受预算约束（M10 的 _fill），所以这里可能为负——
        # 负预算 = 已经超了，原文一条都不给，别让它雪上加霜。
        budget = max(0, mem_tokens - res.total_tokens)

    ask = text or (res.query.text if res.query is not None else "")
    out = DrillResult(budget=budget, detail=wants_detail(ask))
    left = budget

    for it in res.items[:TOP_N]:
        if not out.detail and not it.pinned:
            out.skipped.append((it, "not_detail"))
            continue
        # 关键词一个都没命中时，items 是按 weight 兜底的 8 条——它们和这句话
        # 没关系。给它们贴"原话"标签比不给更糟：模型会把无关的原文当成答案。
        # pinned 除外，钉住的事件本来就与"这次问什么"无关。
        if res.degraded and not it.pinned:
            out.skipped.append((it, "degraded"))
            continue
        if len(out.drilled) >= max_raws:
            out.skipped.append((it, "max_raws"))
            continue
        # 第一条过 200 的门，后续按"还装不装得下一句话"判（见 MIN_RAW_TAIL_TOKENS）
        gate = raw_min if not out.drilled else MIN_RAW_TAIL_TOKENS
        if left < gate:
            out.skipped.append((it, "budget"))
            continue
        raw = (it.event.raw or "").strip()
        if not raw:
            out.skipped.append((it, "no_raw"))
            continue

        cap = min(left, raw_max)
        piece = _cut(_one_line(raw), cap)
        it.raw_text = piece
        it.raw_tokens = estimate_tokens(piece)
        it.depth = DEPTH_RAW
        left -= it.raw_tokens
        out.used += it.raw_tokens
        out.drilled.append(it)

    return out
