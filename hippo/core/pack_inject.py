"""上下文装配动态块、D80 状态持久化与 messages 注入（M13）。"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from .affect import BASELINE, MOODS, TAU_MINUTES, decay_moods, render_line
from .curiosity import note_user_turn, speak as speak_curiosity
from .doubt import format_doubt, pick_doubt
from .giveup import GIVEUP_PROTOCOL
from .ledger import recall as recall_lesson
from .pack_blocks import Block
from .rank import L2Result, MemoryItem
from .topic import Trigger, save_keywords
from .turns import estimate_tokens

def _fmt_plan(p: Any, now_ts: int, tz: str = "Asia/Shanghai") -> str:
    """M19.3 到点注入格式。手册快照：

        [计划] 现在是 08:00，到点了：叫用户起来干活
        原话：「明天8点叫我起来干活」
        （这条晚了 25 分钟）

    原话必须带——"明天8点"四个字是用户自己的表述，比任何转述都
    能唤起"我说过这话"的记忆（原文是唯一真相源，对计划同样成立）。
    missed 的说明只进第一条 line 的下一行，不展开小作文。
    """
    try:
        hhmm = datetime.fromtimestamp(now_ts, ZoneInfo(tz or "Asia/Shanghai")).strftime("%H:%M")
    except Exception:  # noqa: BLE001
        hhmm = datetime.fromtimestamp(now_ts).strftime("%H:%M")
    lines = [f"[计划] 现在是 {hhmm}，到点了：{p.content}"]
    if p.raw_hint:
        lines.append(f"原话：「{p.raw_hint}」")
    if p.missed:
        late = max((now_ts - p.due_at) // 60, 1)
        lines.append(f"（这条晚了 {late} 分钟）")
    return "\n".join(lines)


def _dynamic(store: Any, session: str, now: datetime, cfg: Any = None,
             upcoming_action: str = "", tz: str = "Asia/Shanghai"
             ) -> tuple[str, list[str]]:
    """E 段。教训 > 存疑 > 计划 > 情绪，超预算先丢情绪（手册 M13.1）。

    顺序 = 优先级。Block 裁剪是从后往前砍行，所以越靠前越保命。
    教训放最前：它只在你**真要动手**时才出现，而"别重犯上次那个错"
    比"我还有个疑问没问"重要得多。
    """
    parts: list[str] = []
    drop: list[str] = []

    # 0) 教训（M23.3）：只在打算做自主动作时定向检索，常规对话不出现。
    if upcoming_action and hasattr(store, "regrets"):
        rows = recall_lesson(store, session, upcoming_action, limit=1)
        if rows:
            parts.append(f"[教训] {rows[0].summary}")

    # 1) 好奇（M25）：队列里有一条、额度够、不在静默时段，就交出去。
    #    说了好奇就不再塞疑问——同一轮里两个问号，用户只会觉得被盘问。
    now_ts0 = int(now.timestamp())
    asked = speak_curiosity(store, session, now=now_ts0, cfg=cfg)
    if asked:
        parts.append(f"[想问] 这轮回答的开头，先用一句话自然地问我：{asked}")

    # 2) 存疑（M18.2）：限流器挑一条。一轮最多 1 条、8 轮内不重复、
    #    一条疑问最多问 2 次——约束全在 pick_doubt 里，pack 只负责渲染。
    turn = int(store.get_state(session, "turn_no", "0") or 0)
    d = None if asked else pick_doubt(
        store, session, turn, now_ts=int(now.timestamp()), cfg=cfg)
    if d is not None:
        parts.append(format_doubt(d.question))

    # 2) 计划（M19.3）：刚触发的（scheduler 已 mark fired）+ 到点未触发
    #    的（scheduler 没跑时兜底）。窗口 10 分钟：用户不一定秒回，
    #    窗口太窄模型根本没机会提。defer 过的（fired=0 且 due_at 推后）
    #    自动从两个列表里消失，天然不重复注入。
    now_ts = int(now.timestamp())
    fired_plans = store.recent_fired_plans(session, now_ts=now_ts, minutes=10) \
        if hasattr(store, "recent_fired_plans") else []
    pending_plans = [p for p in store.due_plans(now_ts) if p.session == session]
    seen_ids: set[int] = set()
    for p in fired_plans + pending_plans:
        if p.id in seen_ids:
            continue
        seen_ids.add(p.id)
        parts.append(_fmt_plan(p, now_ts, tz=tz))

    # 3) 情绪：一行行为指令（M20.3），lazy 衰减到当前时刻（M20.1）
    a = store.get_affect(session)
    if a is not None:
        moods = {m: getattr(a, m) for m in MOODS}
        base = cfg.affect.baseline if cfg is not None else BASELINE
        tau = cfg.affect.tau_minutes if cfg is not None else TAU_MINUTES
        minutes = (now.timestamp() - a.updated) / 60.0 if a.updated else 0.0
        moods = decay_moods(moods, baseline=base, tau=tau, minutes=minutes)
        parts.append(render_line(moods, baseline=base))

    if not parts:
        return "", drop
    return "\n".join(parts), drop


def _anchor(now: datetime, tz: str) -> str:
    """时间锚。**只到分钟**——带秒的话每分钟都在变，缓存全碎。"""
    try:
        dt = now.astimezone(ZoneInfo(tz or "Asia/Shanghai"))
    except Exception:  # noqa: BLE001
        dt = now
    return f"[现在 {dt:%Y-%m-%d %H:%M}]"


def _drop_regret(res: L2Result) -> L2Result:
    """D 段不装懊悔记忆（M23.3 第 4 条："不进常规 pack"）。

    **为什么不在检索层排除**：retrieve._EXCLUDE_KINDS 只排 idle/raw/giveup。
    regret 是正经记忆（w0=0.85，能活 180 天），该被 `hippo recall` 查到、
    该在评测里被数到。要拦的是"自动注入"——它一旦混进 D 段，会在
    与教训无关的话题里冒出来，读起来像 AI 在自怨自艾。

    拦在装配层还有个好处：drill 的原文配额是按 res.items 分的，
    这里重建一条 res，配额自然就落到真正要发出去的那几条上。
    """
    kept = [it for it in res.items if it.event.kind != "regret"]
    if len(kept) == len(res.items):
        return res
    return L2Result(items=kept, candidates=res.candidates, matched=res.matched,
                    total_tokens=sum(it.tokens for it in kept),
                    elapsed_ms=res.elapsed_ms, query=res.query,
                    degraded=res.degraded, budget=res.budget)


def _overlap(a: list[int], b: list[int]) -> float:
    """两轮结果的 Jaccard。用 id 比较 = 比较事实，不比较语义。"""
    if not a or not b:
        return 0.0
    sa, sb = set(a), set(b)
    return len(sa & sb) / len(sa | sb)


def _read_ids(store: Any, session: str) -> list[int]:
    raw = store.get_state(session, "last_pack_ids", "")
    return [int(x) for x in raw.split() if x.isdigit()]


def _save_state(store: Any, session: str, mem_text: str,
                items: list[MemoryItem], trig: Trigger,
                inj_ids: list[int] | None = None) -> None:
    """回填会话状态。**这一步漏了，下一轮永远 cold_start**，缓存全废。

    `last_pack_ids` 存的是**真正渲染出去的** id（`inj_ids`），不是 `items`
    全量。差别在 D 段被裁剪过的时候：

        items 8 条 → 预算裁到 5 条 → 渲染 5 条
        存 items 全量 → 下一轮复用时会去"加固"那 3 条从来没发出去过的
                      → recall_count 虚高 → 它们的半衰期被凭空延长

    同一个 id 列表既做 D80 的重合判定，又做 M14.3 的加固对象——两件事
    的定义都是"上一轮真的装了什么"，用同一份数据才对。
    """
    ids_out = inj_ids if inj_ids is not None else [it.id for it in items]
    store.set_state(session, "last_pack_d", mem_text)
    store.set_state(session, "last_pack_ids", " ".join(str(i) for i in ids_out))
    ids: set[int] = set()
    for it in items:
        ids.update(it.event.entities)
    # 关键词取"这一轮用户说的话"而不是记忆块的——M12 判的是"这句话和上一轮
    # 的话题像不像"，用记忆块的 30 个词会让分母失控（覆盖率会接近 0）。
    save_keywords(store, session, trig.keywords, ids)


# ------------------------------------------------------------------ 注入
_ANCHOR_PREFIX = "[现在 "


def split_anchor(text: str) -> tuple[str, str]:
    """把时间锚从句尾切出来。锚要单独插到**对话最后**，不能留在 head 里。

    head 在对话之前（缓存前缀），锚在对话之后（每轮都变）。
    两者放一起的话，锚一变，后面的对话历史全部 miss。
    """
    lines = (text or "").rstrip().split("\n")
    if lines and lines[-1].startswith(_ANCHOR_PREFIX):
        return "\n".join(lines[:-1]).rstrip(), lines[-1]
    return (text or "").rstrip(), ""


def inject(messages: list[dict[str, Any]], text: str) -> list[dict[str, Any]]:
    """把 pack 的内容注入 messages。返回**新列表**，不改调用方的对象。

    两处插入：

      head → 最前面。客户端已有 system 时拼在它前面（合并成一条），
             不新增第二条 system——两条 system 会让模型不知道该听谁的。

      tail → **最后一条 user 的内容前面**，不是单独一条 message。

    tail 为什么并入 user 而不是单独一条 system：两种做法对缓存**几乎等价**
    （离线实测 93% vs 94%，差别在一条消息的格式开销），因为锚无论如何
    都在"历史之后"——前缀在锚处断开，前面的 head 和历史照样命中。

    真正致命的是把锚放到**最前面**：那会把后面所有内容（head 主体 + 全部
    历史）都推出缓存。这条才是 §5.2 那句话的意思。

    选并入 user，是因为它少一条 message，而且"现在几点"紧挨着用户这句话，
    模型读起来更自然。
    """
    head, tail = split_anchor(text)
    if not head:
        return messages

    msgs = [dict(m) for m in messages or []]
    first = msgs[0] if msgs else None
    if first is not None and first.get("role") == "system" and isinstance(
            first.get("content"), str):
        first["content"] = head + "\n" + first["content"]
    else:
        msgs.insert(0, {"role": "system", "content": head})

    if tail:
        for m in reversed(msgs):
            if m.get("role") == "user" and isinstance(m.get("content"), str):
                m["content"] = tail + "\n" + m["content"]
                break
    return msgs
