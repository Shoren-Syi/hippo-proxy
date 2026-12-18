"""上下文装配基础数据与 A-D 静态块构造（M13）。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from ..log import get_logger
from .card import render_traits
from .drill import DrillResult, format_event
from .giveup import GIVEUP_PROTOCOL
from .models import Event
from .rank import MemoryItem
from .store import fact_keys
from .topic import Trigger
from .turns import estimate_tokens

log = get_logger("pack")

_DEFAULT_PERSONA = """# 我是谁

你是一个记得住事的对话伙伴。你记得这个人说过的话，但不会把记忆背出来，
只在合适的时候自然地用上。

## 行为准则

- 不确定的事，问一次就好，问完不再纠结。
- 不知道就说不知道。人也会忘事，这不是缺陷。
- 做不到的事可以直说，不要硬编。"""



@dataclass
class Block:
    name: str
    text: str = ""
    tokens: int = 0
    budget: int = 0
    dropped: list[str] = field(default_factory=list)

    @property
    def used(self) -> bool:
        return bool(self.text.strip())


@dataclass
class PackResult:
    text: str
    blocks: list[Block]
    total_tokens: int
    dropped: list[str] = field(default_factory=list)
    trigger: Trigger | None = None
    items: list[MemoryItem] = field(default_factory=list)
    drilled: DrillResult | None = None
    reused: bool = False           # D 段是否是复用上一轮的
    digest: str = ""               # 全文 sha1 前 12 位，观测缓存用
    warnings: list[str] = field(default_factory=list)   # 给用户看的提示（M16.2）
    degraded: bool = False         # M27.3：预算熔断，只剩 A + C + 锚

    @property
    def by_name(self) -> dict[str, Block]:
        return {b.name: b for b in self.blocks}


# ------------------------------------------------------------------ 各段
def _persona(cfg: Any) -> str:
    """A 段。文件不存在就用兜底模板——**不报错**：没写人设不该让服务起不来。

    M22.1：弃权协议**恒定追加**在人设末尾。协议是功能不是风格——
    用户写自己的人设文件时也照样带，否则弃权出口就没了。人设过长时
    先截人设保协议（协议末尾就在，所以截的是人设主体）。
    """
    path = getattr(cfg, "persona_path", "") if cfg is not None else ""
    text = ""
    if not path:
        db = getattr(cfg, "db_path", "") if cfg is not None else ""
        path = str(Path(db).expanduser().parent / "persona.md") if db else ""
    if path:
        p = Path(path).expanduser()
        try:
            if p.is_file():
                text = p.read_text(encoding="utf-8").strip()
        except OSError:
            log.warning("persona.unreadable", extra={"fields": {"path": str(p)}})
    if not text:
        text = _DEFAULT_PERSONA
    # 人设预算 500 token（estimate 带 1.3 系数，按字符粗算留 200 字给协议）
    budget_chars = 1500
    if len(text) > budget_chars:
        text = text[:budget_chars].rstrip() + "\n\n（以下从简）"
        log.info("persona.truncated", extra={"fields": {"kept": budget_chars}})
    return f"{text}\n\n{GIVEUP_PROTOCOL}"


def _card(store: Any, session: str, budget: int, *, cross: bool = False) -> tuple[str, list[str]]:
    """B 段。按"特征数多的人优先"排，超预算先丢 inferred，再丢低置信。

    `[ctx-v{n}]` 是版本号：内容变了才递增，用来观测缓存失效点。
    用内容哈希的前 2 位当版本号——不引状态、不用自增计数器，
    而且"内容一样版本就一样"是天然成立的。
    """
    drop: list[str] = []
    rows: list[tuple[int, str, str]] = []
    if cross:
        # 跨会话：特征属于"这个人"，新开会话不该失忆。
        # 事件/计划/存疑仍然严格按会话隔离。
        grouped: dict[str, list[Any]] = {}
        for tr, who in store.list_traits_cross():
            grouped.setdefault(who or _SELF, []).append(tr)
        for idx, (who, traits) in enumerate(grouped.items()):
            lines = render_traits(traits)
            if not lines:
                continue
            rows.append((idx, who, "\n".join(lines)))
    else:
        ents = store.list_entities(session)
        for e in ents:
            traits = store.list_traits(e.id)
            lines = render_traits(traits)
            if not lines:
                continue
            rows.append((e.id, e.canonical, "\n".join(lines)))
    if not rows:
        return "", drop

    rows.sort(key=lambda r: (-len(r[2].splitlines()), r[0]))
    head = "# 我认识的"
    body = "\n".join(f"{name}：{txt.replace(chr(10), '；')}" for _, name, txt in rows)
    text = f"{head}\n{body}"

    # 超预算：从**最后一个人**开始丢（排序已经把"特征多的"放前面了）
    while estimate_tokens(text) > budget and len(rows) > 1:
        _, name, _ = rows.pop()
        drop.append(f"card:{name}")
        body = "\n".join(f"{n}：{t.replace(chr(10), '；')}" for _, n, t in rows)
        text = f"{head}\n{body}"
    if estimate_tokens(text) > budget:
        # 只剩一个人还超：截断而不是丢光——丢光等于不认识任何人
        from .rank import clip_tokens
        text = clip_tokens(text, max(10, budget - 2)) + "…"
    return text, drop


_SELF = "用户"   # 没挂实体的事实算在谁头上


def _pinned(store: Any, session: str, *, highlight: bool = True,
            cross: bool = False) -> tuple[str, list[str], int]:
    """C 段。两类东西：用户钉住的事件，和**每个槽位最新的那条事实**。

    ## 去重必须按 (人, 槽)，不能只按槽

    M13 第一版是 `latest[f.key]`，只按槽去重。真机库上直接出错：

        老王 commute=飞机 / 小李 commute=高铁 / 用户 commute=步行
        → prompt 里变成 "commute=飞机"

    三个人的通勤被压成一条，捡了 `valid_from` 最大的那个（老王的）。
    **数据是对的（facts 表里 entity_id 分明），是渲染把 `who` 丢了。**

    这条教训值得记：M13 当时我看到这个现象，判断成"facts 表里同一个 key
    有三条 active，是 M8 写坏的"。去库里一查才发现三条分属三个 entity、
    各自只有一条 active。**症状在渲染层，我去查了数据层，然后按错误结论
    给 M14 派了一个不需要做的活（给 facts 加 entity 列）。**

    ## 多值槽要全留

    `diet` 是 card=multi：不吃辣、不吃香菜是两件事，压缩成一条就丢信息。
    同一个值重复出现（真机库里两条"不吃辣"，不同事件抽出来的）要去重，
    否则 prompt 里会出现 `diet=不吃辣/不吃辣`——正确但难看，而且白占 token。
    """
    lines: list[str] = []
    for e in store.list_pinned(session):
        lines.append(f"- {e.summary or e.raw}")

    # (谁, 槽) → [(valid_from, 值)]，多值槽留着全部
    latest: dict[tuple[str, str], list[tuple[int, str]]] = {}
    fact_rows = (store.list_facts_cross(include_historical=False) if cross
                 else store.list_facts(session, include_historical=False))
    for f, who in fact_rows:
        if f.valid_from is None:
            continue
        k = (who or _SELF, f.key)
        latest.setdefault(k, []).append((int(f.valid_from), f.value, f.card))

    if latest:
        # 一人一行，行内按槽名排序。一条事实一行会把 C 段从 110 token
        # 顶到 250（16 行 × 行首开销），实测直接超预算、把最后 4 条丢掉。
        per: dict[str, list[str]] = {}
        for who, key in sorted(latest, key=lambda x: (x[0] != _SELF, x[0], x[1])):
            got = sorted(latest[(who, key)], key=lambda x: -x[0])
            card = got[0][2]
            vals: list[str] = []
            for _, v, _c in got:
                if v not in vals:
                    vals.append(v)
            if card != "multi":
                vals = vals[:1]        # 单值槽以最后一次说的为准
            per.setdefault(who, []).append(f"{key}={('、'.join(vals))}")
        lines.append("已知：")
        for who in sorted(per, key=lambda x: (x != _SELF, x)):
            lines.append(f"- {who}：{'；'.join(per[who])}")

    # ---- 重点标注层：最近 + 最重要的几条，每轮固定带
    #
    # 设计里这一层不是"用户手动 pin"，而是"越重要带得越多"：
    # 基础 3 条（按 权重→新近），权重 >= 0.8 的可以多带，最多 6 条。
    # 放在 C 段而不是检索段，因为它不依赖本轮问了什么。
    recent: list[tuple[Event, float]] = []
    try:
        if not highlight:
            raise RuntimeError("degraded")
        already = {e.id for e in store.list_pinned(session)}
        for ev in store.highlight_events(session, limit=8):
            if ev.id in already:
                continue
            weight = float(getattr(ev, "weight", 0) or 0)
            if len(recent) >= 3 and weight < 0.8:
                continue
            if len(recent) >= 6:
                break
            recent.append((ev, weight))
    except Exception:  # noqa: BLE001 - 标注层缺失不该影响装配
        recent = []

    extra_tokens = 0
    if recent:
        block: list[str] = ["最近："]
        for ev, _w in recent:
            day = datetime.fromtimestamp(int(ev.event_time)).strftime("%m-%d")
            kws = " ".join(ev.keyword_list[:3])
            text = (ev.summary or ev.raw or "").strip().replace("\n", " ")[:80]
            block.append(f"- {day} {text}" + (f"（{kws}）" if kws else ""))
        extra_tokens = estimate_tokens("\n".join(block))
        lines.extend(block)

    if not lines:
        return "", [], 0
    return "# 一定要记住的\n" + "\n".join(lines), [], extra_tokens


def _query_bigrams(text: str) -> set[str]:
    """问题里的中文二元组（去掉标点空白）。"""
    import unicodedata
    norm = unicodedata.normalize("NFKC", str(text or "")).lower()
    norm = "".join(c for c in norm if not c.isspace() and c not in "，。、；：！？,.;:!?（）()「」『』\"'“”‘’—…·")
    return {norm[i:i + 2] for i in range(len(norm) - 1)}


def _raw_hit(it: MemoryItem, query: str, *, max_chars: int = 60) -> str:
    """问题里的词命中"原话"、却没命中"摘要"时，返回一小段原话。

    为什么只在这时候补：之前无脑给前 K 条加原文，结果原话按档位预算挤掉了摘要，
    gold 集直接掉 3~4 题（答案本来就在摘要里）。这里加的是**条件**：
    只有"问题里的二元组出现在 raw、但摘要里没有"才补，并且单独加预算，
    不占用摘要的额度。
    """
    if not query:
        return ""
    raw = str(getattr(it.event, "raw", "") or "")
    summary = str(it.text or it.event.summary or "")
    if not raw:
        return ""
    grams = _query_bigrams(query)
    if not grams:
        return ""
    hit = [g for g in grams if g in raw and g not in summary]
    if not hit:
        return ""
    # 从第一个命中位置取一小段，保证包含命中的词
    pos = raw.find(hit[0])
    if pos < 0:
        pos = 0
    return raw[max(0, pos - 10):pos + max_chars].strip()


def _raw_excerpt(it: MemoryItem, *, max_chars: int = 60) -> str:
    """取原话开头一小段（不依赖问题词）。"""
    raw = str(getattr(it.event, "raw", "") or "").strip()
    if not raw:
        return ""
    return raw[:max_chars].strip()


def _raw_turn_block(rows: list[dict], *, max_chars: int = 80) -> tuple[str, int]:
    """原话兜底段（L1_RAW）。事件没命中时，给几句原文当线索。

    单独成段而不是混进事件里：它的优先级更低、格式也不同（没有关键词/权重），
    混排会让模型分不清"这是记忆还是原话"。
    """
    if not rows:
        return "", 0
    lines = ["# 原话（没抽成事件，可能是线索）"]
    for row in rows[:3]:
        text = " ".join(str(row.get("text") or "").split())[:max_chars]
        if not text:
            continue
        try:
            day = datetime.fromtimestamp(int(row.get("ts") or 0)).strftime("%m-%d")
        except (TypeError, ValueError, OSError):
            day = "--"
        lines.append(f"- {day} {text}")
    if len(lines) == 1:
        return "", 0
    body = "\n".join(lines)
    return body, estimate_tokens(body)


def _memory_block(items: list[MemoryItem], drilled: DrillResult | None,
                  query: str = "") -> str:
    """D 段。一条记忆长什么样，**只在 `drill.format_event` 里定义**（M16）。

    这里以前自己拼 `[记忆 · 日期 · tier]` + 关键词 + 摘要，`format_event`
    又拼一套 `[原话 · 日期 · 用户]`。两套并存的后果是改一处忘一处，
    而且症状是"CLI 预览看着对、真进 prompt 的不对"——最难查的那种。

    现在只做一件事：把每条 item 交给 `format_event`，它按 tier 分档：
        hot  → 关键词 + 摘要（pinned 再加一行原文）
        warm → 关键词 + 摘要
        cold → 关键词
    """
    if not items:
        return ""
    out: list[str] = ["# 我记得的"]
    for ref in items:
        body = ref.raw_text or None
        budget = None
        if body is None and len(out) <= 3:      # 只给前两条补，控制成本
            # 只在"问题词命中原话、却没进摘要"时补。
            # 试过"前两条无条件给原话"：真实召回只 +1 题，gold 反而掉 1 题
            # （原话按档位预算挤占摘要，而 gold 的答案本来在摘要里），不划算。
            # 只在"问题词命中原话、却没进摘要"时补。
            # 试过"第一条无条件补 50 字原话"：召回 0 提升（答案常不在开头），
            # 白花 token，撤回。
            snippet = _raw_hit(ref, query)
            if snippet:
                body = snippet
                tier = int(getattr(ref.event, "tier", 2) or 2)
                from .drill import TIER_BUDGET
                base = TIER_BUDGET.get(tier, TIER_BUDGET[2])[1]
                # 单独加额度：原话不挤摘要
                budget = base + int(estimate_tokens('原文：""') + estimate_tokens(snippet)) + 4
        # cold 档默认只渲染关键词（省钱）。但**被检索选中的** cold 事件是
        # "本轮问题的候选答案"，只给关键词等于把答案砍掉——实测"恢复密钥
        # 存放在哪"就是这条：选中了，摘要里写着 U 盘，上下文里却只有关键词。
        # 所以选中的 cold 至少按 warm 档渲染摘要头一段。
        depth = None
        if int(getattr(ref.event, "tier", 2) or 2) >= 3 and body is None:
            from .drill import DEPTH_SUMMARY
            depth = DEPTH_SUMMARY
            if budget is None:
                budget = 70
        out.append(format_event(
            ref.event,
            depth=depth,
            summary=ref.text or None,
            body=body,
            max_tokens=budget,
        ))
    return "\n".join(out)


def _targeted_self_fact(store: Any, session: str, question: str) -> str:
    """只对明确问自身单个事实槽的问题，补充当前事实；不猜其他人的身份。"""
    q = re.sub(r"\s+", "", (question or "").lower())
    if not q or any(word in q for word in ("以前", "之前", "过去", "原来", "原先", "当时", "曾经")):
        return ""
    if not any(word in q for word in ("?", "？", "多少", "什么", "哪", "多大", "几", "吗", "呢")):
        return ""
    q = re.sub(r"[?？!！。,.，]", "", q)
    q = re.sub(r"^(?:请问|你还记得|你记得|请告诉我)", "", q)
    if not q.startswith("我"):
        return ""
    q = q[1:]
    # "的"可能出现在时间副词两侧："我的住址" / "我现在的住址" / "我今年的年龄"。
    # 第一版只允许它出现在"现在/今年"前面，于是"我现在的住址是什么"匹配不上，
    # 而"我的住址是什么"能匹配——同一件事换个说法就查不到，纯属正则漏写。
    q = re.sub(r"^(?:的)?(?:今年|现在|目前|平时|当前)?(?:的)?(?:是)?", "", q)
    q = re.sub(r"(?:吗|呢|呀|啊)$", "", q)
    table = fact_keys()
    matches = set()
    for name, key in table.keys.items():
        for alias in (key.cn, *key.aliases):
            token = re.sub(r"\s+", "", alias.lower())
            if len(token) < 2:
                continue
            if q == token or q in (token + "是多少", token + "是什么", token + "多少"):
                matches.add(name)
    if len(matches) != 1:
        return ""
    name = matches.pop()
    rows = [(f, who) for f, who in store.list_facts(session, include_historical=False)
            if f.key == name and (not who or who == _SELF) and f.valid_from is not None]
    if not rows:
        return ""
    rows.sort(key=lambda item: (int(item[0].valid_from or 0), item[0].id), reverse=True)
    spec = table.get(name)
    values = list(dict.fromkeys(re.sub(r"\s+", " ", f.value).strip() for f, _ in rows if f.value.strip()))
    if not values:
        return ""
    if spec and spec.single:
        values = values[:1]
    elif len(values) > 3:
        values = values[:3] + ["等"]
    return f"[当前事实] 用户的{spec.cn if spec else name}：{'、'.join(values)}"
