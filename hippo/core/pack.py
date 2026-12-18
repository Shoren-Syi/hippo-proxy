"""上下文装配（M13）—— 全场唯一的出口。

记忆、预算、注入格式、顺序，全部只在这一个文件里。调"AI 记性好不好"
只改这里，不用碰检索和抽取。

## 为什么顺序不能改（这不是审美）

DeepSeek 的 KV 缓存是**按前缀字节匹配**的，命中部分约 1/10 价格。
所以稳定内容必须在前、易变内容必须在后：

    A 人设 500        ← 装完就不动
    B 角色卡 400      ← 人变了才动（换版本号）
    C 钉住 200        ← 用户手动钉的，很少动
    D 记忆块 600      ← 话题不变则原样复用
    E 动态 150        ← 每轮可能变
    时间锚 20         ← 每分钟都变，必须最后

时间锚放开头的话，每轮前缀都不同，缓存 100% 失效，成本直接翻十倍。
`test_m13_2_order.py::test_anchor_is_last` 专门守这条——防止后人重构时
"顺手"把它挪到 system 开头。

## 决策 D79：1100 是硬上限，分项预算是"上限的上限"

手册的分项加起来 1870（500+400+200+600+150+20），DoD 却写"每轮 ≤1100"。
两者不可能同时成立。

我的处理：**1100 是硬约束**，分项数字是"这一段最多能占多少"。
实际装配时先按分项装，总超 1100 就从优先级最低的块开始砍：

    D 记忆 → E 动态 → B 角色卡 → C 钉住 → A 人设 → 锚

顺序的依据是"没了它，这段对话还成不成立"：D 砍掉两条摘要，AI 少知道两件事；
A 砍掉，它就不是那个人了。

## 决策 D80：结果级复用，而不是"话题级判断"

M12 量出来触发率 45%——如果每轮都重新装 D 段，缓存命中率会很难看
（D 占 600/1100）。

但"重新检索"不等于"内容变了"。所以这里比较的是**检索结果本身**：

    新一轮的 8 条 id 和上一轮的 8 条重合 ≥ 60% → 直接复用上一轮的 D 段字节

这是唯一不看语义、只看事实的判据。语义会猜错，id 不会。

## 确定性是怎么保证的

同样的输入必须产出同样的字节，否则缓存永远不命中，而且"缓存命中率掉了"
这种故障会变成玄学。三条纪律：

1. 不用 `json.dumps(dict)` 拼任何东西（dict 顺序在 3.7+ 是插入序，但
   一旦有人改成 `set` 就完了）。全部手写模板。
2. 所有浮点数不进 prompt。分数、置信度都是内部排序用的，写进去只会
   因为 `0.7000000001` 这种问题让字节变来变去。
3. 时间锚只写到**分钟**。写秒的话每分钟都在变，虽然 D 段没变，
   整条串还是新的。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from ..log import get_logger
from .affect import BASELINE, MOODS, TAU_MINUTES, decay_moods, render_line
from .card import render_traits
from .curiosity import note_user_turn, speak as speak_curiosity
from .giveup import GIVEUP_PROTOCOL
from .doubt import format_doubt, pick_doubt
from .drill import DrillResult, drill, format_event
from .ledger import recall as recall_lesson
from .rank import L2Result, MemoryItem, l2_search
from .topic import Trigger, save_keywords, should_retrieve
from .turns import estimate_tokens
from .store import fact_keys

log = get_logger("pack")

__all__ = ["Block", "PackResult", "pack", "render", "TOTAL_BUDGET", "BLOCKS"]

TOTAL_BUDGET = 1100

# 稳定段版本号的占位符。先按最终长度占位、等裁剪落地后再换成真值，
# 是为了让预算计算和实际注入看到同一份字节（详见 pack() 里那段注释）。
_VSLOT = "[ctx-v0000]"

# 顺序即优先级（从高到低）。裁剪按**反序**进行。
BLOCKS = ("persona", "card", "pinned", "memory", "dynamic", "anchor")

# 钉住条数的提醒下限。1~2 条即使很长也不提——那不是失控，是用户就是想记两件事。
# 提醒的价值在"你攒了 12 条，每条都在每轮花钱"这个量级上。
PIN_WARN_MIN = 5

_LABEL = {
    "persona": "A 人设",
    "card": "B 角色卡",
    "pinned": "C 钉住",
    "memory": "D 记忆",
    "dynamic": "E 动态",
    "anchor": "时间锚",
}

_SEP = "\n---\n"

from .pack_blocks import (
    Block, PackResult, _DEFAULT_PERSONA, _SELF, _card, _memory_block,
    _persona, _pinned, _query_bigrams, _raw_excerpt, _raw_hit,
    _raw_turn_block, _targeted_self_fact,
)
from .pack_inject import (
    _ANCHOR_PREFIX, _anchor, _drop_regret, _dynamic, _fmt_plan, _overlap,
    _read_ids, _save_state, inject, split_anchor,
)

def _trim_to(block: Block, limit: int) -> None:
    """把一段砍到 limit token 以内。按行砍，砍掉的记进 dropped。"""
    if block.tokens <= limit:
        return
    lines = block.text.split("\n")
    while lines and estimate_tokens("\n".join(lines)) > limit:
        gone = lines.pop()
        if gone.strip():
            block.dropped.append(f"{block.name}:{gone[:16]}")
    if block.name == "memory":
        # 允许退化为关键词，但不能把没有任何内容的事件标题当作一条记忆。
        if lines and lines[-1].startswith("[记忆 · "):
            block.dropped.append(f"memory:{lines.pop()[:16]}")
        if lines == ["# 我记得的"]:
            lines.clear()
    block.text = "\n".join(lines)
    block.tokens = estimate_tokens(block.text)


def render(p: PackResult) -> str:
    """把各段拼成一个字符串。**固定分隔符，无空行，无随机顺序。**"""
    return _SEP.join(b.text.strip() for b in p.blocks if b.used)


def _pack_degraded(store: Any, session: str, *, cfg: Any, now: datetime,
                   tz: str, budget_of: dict[str, int]) -> PackResult:
    """预算熔断下的最小装配：A 人设 + C 钉住 + 时间锚。

    三件事刻意不做：
      - 不检索（D 段整块不装，省的是每轮最大的一笔）
      - 不读角色卡（B 段要遍历实体和特征，是纯开销）
      - 不写 last_pack_*（避免恢复后复用到一个空记忆块）

    锚留下的理由见 core/budget.py 的模块注释：没有日期，"明天提醒你"
    会直接说错，那不是变笨，是说错。

    `[ctx-v]` 版本号这里只哈希 A+C，和正常模式（A+B+C）不同，
    所以**模式切换那一次必然掉一次缓存**。这是有意的取舍：降级期间
    去读 B 段（遍历实体 + 特征）只为让版本号一致，省下的钱还不够付
    那几毫秒的 CPU。降级是临时状态，一次 miss 可以接受。
    """
    persona = Block("persona", _persona(cfg), budget=budget_of["persona"])
    pin_text, pin_drop, _pin_extra = _pinned(store, session, highlight=False)
    pinned = Block("pinned", pin_text, budget=budget_of["pinned"] + _pin_extra, dropped=pin_drop)
    anchor = Block("anchor", _anchor(now, tz), budget=budget_of["anchor"])

    stable = persona.text + "\x00" + pinned.text
    version = hashlib.sha1(stable.encode("utf-8")).hexdigest()[:4]
    if persona.text.strip():
        persona.text = f"[ctx-v{version}]\n" + persona.text

    blocks = [persona, pinned, anchor]
    for b in blocks:
        b.tokens = estimate_tokens(b.text)
    _trim_to(persona, budget_of["persona"])
    _trim_to(pinned, budget_of["pinned"])
    total = sum(b.tokens for b in blocks)
    if total > TOTAL_BUDGET:
        # 只可能是人设文件 + 钉住本身超标（A 500 + C 200 + 锚 20 远小于 1100，
        # 但用户可以把 persona_tokens 配成 4000）。照 D79 砍人设，保住锚。
        over = total - TOTAL_BUDGET
        _trim_to(persona, max(0, persona.tokens - over))
        total = sum(b.tokens for b in blocks)

    out = PackResult(
        text="", blocks=blocks, total_tokens=total,
        dropped=list(persona.dropped) + list(pinned.dropped),
        trigger=Trigger(False, "budget_degrade", 0.0),
        degraded=True,
    )
    out.text = render(out)
    out.total_tokens = estimate_tokens(out.text)
    out.digest = hashlib.sha1(out.text.encode("utf-8")).hexdigest()[:12]
    return out


# ------------------------------------------------------------------ 主流程
def pack(
    store: Any,
    session: str,
    user_msg: str = "",
    *,
    cfg: Any = None,
    now: datetime | None = None,
    tz: str | None = None,
    use_cache: bool = True,
    upcoming_action: str = "",
    degrade: bool = False,
) -> PackResult:
    """装配这一轮的上下文。

    `use_cache=False` 只给测试用（强制重新检索）。线上永远是 True。
    `upcoming_action` 非空 = 这一轮 AI 打算做自主动作，把同类懊悔
    定向翻出来（M23.3）。常规对话不传，懊悔就不会出现在 prompt 里。
    `degrade=True` = 日预算熔断（M27.3），只装 A/C/锚，不检索、不读卡片。
    """
    cfg = cfg if cfg is not None else getattr(store, "cfg", None)
    now = now or datetime.now()
    tz = tz or getattr(cfg, "timezone", "Asia/Shanghai") or "Asia/Shanghai"

    pack_cfg = getattr(cfg, "pack", None) or getattr(store, "pack_cfg", None)
    budget_of = {
        "persona": int(getattr(pack_cfg, "persona_tokens", 500)),
        "card": int(getattr(pack_cfg, "cards_tokens", 400)),
        "pinned": int(getattr(pack_cfg, "pinned_tokens", 200)),
        "memory": int(getattr(pack_cfg, "memory_tokens", 600)),
        "dynamic": int(getattr(pack_cfg, "dynamic_tokens", 150)),
        "anchor": 20,
    }

    # ---- 0. 用户这一句有没有接上次的追问（M25）
    # 必须放在取问题之前：同一轮里"先认领回应、再问新问题"，
    # 反过来会把刚问出去的那句当成用户已经回应过。
    if user_msg:
        try:
            note_user_turn(store, session, user_msg,
                           now=int(now.timestamp()), cfg=cfg)
        except Exception as exc:  # noqa: BLE001 - 好奇记账失败不该影响打包
            log.warning("curiosity.note.failed", extra={"fields": {"err": str(exc)}})

    # ---- 0.5 预算熔断（M27.3）：只剩 A + C + 锚
    #
    # 放在检索之前，而不是"检索完再决定装不装"：降级要省的是**钱和时间**，
    # 检索一次 L1+L2 是几毫秒加几百条候选的构造，白跑没有意义。
    #
    # 不写 last_pack_d / last_pack_ids：降级那几轮的 D 段是空的，写进去
    # 会把恢复后的第一轮"复用"成一个空记忆块——这正是 M13 反复强调的
    # "状态回填写错一步，下一轮就静默失忆"。
    if degrade:
        return _pack_degraded(store, session, cfg=cfg, now=now, tz=tz,
                              budget_of=budget_of)

    # ---- 1. 要不要检索（M12）
    # 检索用的问题串截断：超长粘贴（5 万字）会让 n-gram 分词吃掉 140ms，
    # 而 4000 字之外的词对"这一轮该想起什么"没有贡献。
    user_msg = str(user_msg or "")[:4000]
    trig = should_retrieve(store, session, user_msg) if user_msg else None
    items: list[MemoryItem] = []
    raw_turns: list[dict] = []
    dr: DrillResult | None = None
    reused = False
    inj_ids: list[int] = []      # 这一轮真正进了 prompt 的事件（M14.3 用）

    if trig is not None and trig.fire:
        res: L2Result = l2_search(store, session, user_msg,
                                   use_raw=bool(getattr(getattr(cfg, "retrieve", None),
                                                        "raw_turns", True)),
                                   use_recent=bool(getattr(getattr(cfg, "retrieve", None),
                                                           "raw_recent", False)))
        res = _drop_regret(res)
        items = res.items
        raw_turns = list(getattr(res, "raw_turns", []) or [])
        dr = drill(store, res, text=user_msg, tz=tz)

        # ---- 结果级复用（D80）
        if use_cache:
            old_ids = _read_ids(store, session)
            new_ids = [it.id for it in items]
            if old_ids and _overlap(old_ids, new_ids) >= 0.6:
                old_d = store.get_state(session, "last_pack_d", "")
                if old_d:
                    reused = True
                    # 复用的是**旧字节**，所以这一轮真正进 prompt 的是 old_ids。
                    # 记下来，M14.3 的召回加固要用——记 new_ids 会加固到
                    # 那些"检索到了但没渲染"的事件上，recall_count 会虚高。
                    inj_ids = list(old_ids)
                    store.set_state(session, "last_pack_ids", " ".join(map(str, new_ids)))
    else:
        # 不检索：直接复用上一轮的 D 段
        if use_cache:
            old_d = store.get_state(session, "last_pack_d", "")
            if old_d:
                reused = True
                inj_ids = _read_ids(store, session)
        trig = trig or Trigger(False, "no_query", 0.0)

    # ---- 2. 各段
    blocks: list[Block] = []
    dropped: list[str] = []

    # A 段先按最终长度占位版本号（和 `[ctx-vxxxx]` 等长），真值等裁剪
    # 全部落地后再填，这样预算数字和实际注入的字节是同一份。
    persona_body = _persona(cfg)
    persona = Block("persona",
                    (f"{_VSLOT}\n" + persona_body) if persona_body.strip() else "",
                    budget=budget_of["persona"])
    # 跨会话范围：事实/特征属于"这个人"，事件/计划/存疑仍按会话隔离
    cross = bool(getattr(getattr(cfg, "retrieve", None), "cross_session", True))
    card_text, card_drop = _card(store, session, budget_of["card"], cross=cross)
    card = Block("card", card_text, budget=budget_of["card"], dropped=card_drop)
    pin_text, pin_drop, pin_extra = _pinned(store, session, cross=cross)
    # 会话摘要放 C 段（必记），不放 D 段：总预算吃紧时 D 段最先被砍，
    # 放那儿等于白写。它是任务型对话里"总是存在"的锚点。
    try:
        # 直接读状态，不走 digest 模块的 import：实测跨模块调用在这里拿不到值
        # （外层能读到 134 字，进了 pack 就是空），换成本地读取后正常。
        _digest = str(store.get_state(session, "session_digest", "") or "")
    except Exception:  # noqa: BLE001 - 摘要缺失不影响装配
        _digest = ""
    _digest_line = f"[会话摘要] {_digest}" if _digest else ""
    if _digest_line:
        pin_text = _digest_line + ("\n" + pin_text if pin_text else "")
    # C 段原来的预算只够放事实；摘要单独占一行、单独给额度，
    # 否则 _trim_to 会把这一行（也是唯一一行）弹掉，摘要等于没注入。
    pin_budget = budget_of["pinned"] + pin_extra + (estimate_tokens(_digest_line) if _digest_line else 0)
    pinned = Block("pinned", pin_text, budget=pin_budget, dropped=pin_drop)

    raw_extra = 0
    if reused:
        mem_text = store.get_state(session, "last_pack_d", "")
    else:
        mem_text = _memory_block(items, dr, query=user_msg or "")
        raw_text, raw_extra = _raw_turn_block(raw_turns)
        if raw_text:
            mem_text = f"{mem_text}\n{raw_text}" if mem_text else raw_text
        # 裁剪是"从后往前砍行"，所以活下来的是前缀。数一下还剩几个条目头，
        # 就知道哪几条真的发出去了——**不能拿 items 全量当注入**，
        # 那会把"考虑过但被砍掉"的也算成被想起（手册 §M14.3 明确禁止）。
        inj_ids = [it.id for it in items[:mem_text.count("[记忆 · ")]]
    memory = Block("memory", mem_text, budget=budget_of["memory"] + raw_extra)
    dyn_text, dyn_drop = _dynamic(store, session, now, cfg=cfg,
                                  upcoming_action=upcoming_action, tz=tz)
    direct_fact = _targeted_self_fact(store, session, user_msg)
    if direct_fact:
        dyn_text = "\n".join(part for part in (direct_fact, dyn_text) if part)
    dynamic = Block("dynamic", dyn_text, budget=budget_of["dynamic"], dropped=dyn_drop)
    anchor = Block("anchor", _anchor(now, tz), budget=budget_of["anchor"])

    for b in (persona, card, pinned, memory, dynamic, anchor):
        b.tokens = estimate_tokens(b.text)
        blocks.append(b)

    # C 段超标提醒（M16.2）。判据是"token 超预算"而不是"条数多"：
    # 3 条 200 字的钉住和 12 条短句一样贵，提醒该按钱算。
    #
    # M27.1：`count_pinned` 挪到 tokens 判断**里面**。之前是无条件先数一遍，
    # 8000 条事件的库上 `count(*) WHERE session=? AND pinned=1` 要 4ms——
    # 占整个 pack 的 20%，而它只服务一条"你钉太多了"的提示。放在短路之后，
    # 语义完全不变（两个条件本来就都要成立），正常用户一次都不再付这个钱。
    warns: list[str] = []
    if pinned.tokens > budget_of["pinned"]:
        n_pin = store.count_pinned(session)
        if n_pin >= PIN_WARN_MIN and store.pin_warn_once(session, n_pin, pinned.tokens):
            warns.append(
                f"你钉了 {n_pin} 条记忆，C 段已经 {pinned.tokens} token"
                f"（预算 {budget_of['pinned']}），要不要清理几条？"
                f"用 `hippo pin --list` 看，`hippo pin --event N --off` 撤销。")

    # ---- 3. 先按分项预算裁
    for b in blocks:
        if b.name == "anchor":
            continue          # 不裁
        _trim_to(b, b.budget)

    # 角色卡是稳定的背景，检索记忆是针对本轮问题的内容。只有总预算
    # 真正不足且有检索结果时，才收缩过长角色卡，并保留至少 200 token。
    # 这样不必在空闲或普通对话中降低角色信息，也避免一张大卡挤掉本轮答案。
    pre_total = sum(b.tokens for b in blocks)
    card_floor = min(200, budget_of["card"])
    if memory.used and pre_total > TOTAL_BUDGET and card.tokens > card_floor:
        target = max(card_floor, card.tokens - (pre_total - TOTAL_BUDGET))
        compact, compact_dropped = _card(store, session, target)
        if estimate_tokens(compact) < card.tokens:
            card.text = compact
            card.tokens = estimate_tokens(compact)
            card.dropped.extend(compact_dropped)
            card.dropped.append("card:budget_compacted")

    # ---- 4. 总预算（D79）：按优先级从低到高砍
    order = ["memory", "dynamic", "card", "pinned", "persona"]
    by = {b.name: b for b in blocks}
    total = sum(b.tokens for b in blocks)
    for name in order:
        if total <= TOTAL_BUDGET:
            break
        b = by[name]
        over = total - TOTAL_BUDGET
        target = max(0, b.tokens - over)
        _trim_to(b, target)
        total = sum(x.tokens for x in blocks)
    if total > TOTAL_BUDGET:
        # 连锚和人设都砍完还超：只可能是人设文件本身超标。截人设，记日志。
        _trim_to(by["persona"], max(0, by["persona"].tokens - (total - TOTAL_BUDGET)))
        total = sum(x.tokens for x in blocks)
        log.warning("pack.over_budget", extra={"fields": {"total": total}})

    # 版本号填真值（手册 M13.2）。裁剪已经落到最终字节，现在算的哈希
    # 才是"实际注入的稳定段"。之前是在裁剪前算，C 段一被裁就对不上：
    # 版本号是缓存的键，键和内容不符时，内容变了还会复用旧前缀。
    if _VSLOT in persona.text:
        body = persona.text.split("\n", 1)[1] if "\n" in persona.text else ""
        stable = body + "\x00" + card.text + "\x00" + pinned.text
        version = hashlib.sha1(stable.encode("utf-8")).hexdigest()[:4]
        # 等长替换，token 数不变，预算结论保持成立。
        persona.text = persona.text.replace(_VSLOT, f"[ctx-v{version}]", 1)

    # 最终总预算裁剪也可能移除事件；只给实际发出的记录回填和加固。
    inj_ids = inj_ids[:by["memory"].text.count("[记忆 · ")]

    for b in blocks:
        dropped.extend(b.dropped)

    out = PackResult(text="", blocks=blocks, total_tokens=total,
                     dropped=dropped, trigger=trig, items=items, drilled=dr,
                     reused=reused, warnings=warns)
    out.text = render(out)
    out.total_tokens = estimate_tokens(out.text)
    out.digest = hashlib.sha1(out.text.encode("utf-8")).hexdigest()[:12]

    # ---- 5. 回填状态（M12 下一轮要用）
    if user_msg:
        _save_state(store, session, by["memory"].text, items, trig, inj_ids)
        # ---- 6. 召回加固（M14.3）。只记真的进了 prompt 的那些。
        if inj_ids:
            try:
                store.touch_events(inj_ids, when=int(now.timestamp()))
            except Exception as exc:      # 加固失败不影响这一轮回复
                log.warning("pack.touch_failed", extra={"fields": {"err": str(exc)}})
    return out
