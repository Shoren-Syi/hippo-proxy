"""夜间巩固（M15）：把"同一件事说了三遍"合成一条。

## 这个模块为什么要写这么长的注释

因为它的判据是**用量出来的**，不是拍出来的，而量出来的结论和手册不一样。
不写清楚，下一个人会以为阈值是随手定的，然后随手改掉。

## 判据怎么定的（`tools/probe_dup.py` 的结论）

手册给的是「关键词 Jaccard × 0.6 + 摘要 trigram Jaccard × 0.4，阈值 0.75」。
在真机库和 30 天模拟数据上跑，这套东西**归零**：

    应合并的对里，手册公式的最高分是 0.62，中位数 0.12 —— 0.75 一条都够不着
    原因：重复陈述往往第二遍更简短，Jaccard 的分母被第一遍的丰富度撑大
         （这就是 M12 的 D75 已经量过一次的同一个坑）

换成**覆盖率**（分母取较小一方）之后，分数才和"是不是同一件事"对上。
但覆盖率单独用会连锁：`住朝阳`—`更正为海淀`—`搬家到海淀` 会被串成
一个 5 条的簇，把"改过"这件事抹平。

最后定下来的三层：

    1. 候选对   同 session、30 天内、至少 1 个关键词重合（倒排配对，不 O(n²)）
    2. 强判据   覆盖率 + 小样本时要求完全包含（cov_strict）→ 自动合并
    3. 弱判据   只有覆盖率过线（kw_cov）→ 合并但记 strong=0，可 unmerge

## 一个必须承认的天花板

词面方法分不开两种形状完全一样的对：

    "北大人民医院复查" vs "医院复查"      同一件事，该合
    "微信群里吵起来"   vs "搬工位吵一下"   两件事，不该合

两条都只有 2 个关键词、共享 1 个、覆盖率都是 0.5。**没有任何词面信号
能区分它们**（字符余弦、原文 bigram、IDF 加权都试过，都分不开）。

所以策略是：**宁可漏合，不可错合**。
漏合只是效率问题（多占一个 prompt 名额），错合是不可逆的信息损坏
（原文还在，但检索层再也看不见那条独立的记忆）。
强判据选"小样本要求完全包含"，就是这个取舍的直接体现。
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from ..log import get_logger
from . import doubt
from .telemetry import Span

log = get_logger("consolidate")

from .consolidate_sim import (
    CHAR_THR, CLUSTER_MAX, CORRECTION, STRONG_THR, TIME_GAP_DAYS, WEAK_THR,
    Cluster, DupRow, Report, _DSU, _char_cos, _coverage, candidate_pairs,
    cov_strict, find_clusters, kw_cov,
)


def cluster_cost(cluster: Cluster) -> int:
    """估算重生成摘要要花多少 token（不实际调用）。"""
    n = sum(len(m.raw) for m in cluster.members)
    return int(n * 1.5) + 120


def build_summary_prompt(cluster: Cluster, *, max_len: int = 60) -> list[dict[str, str]]:
    """组"重生成摘要"的 messages。

    **把簇内所有 raw 一起喂**，不是"拿旧摘要再摘要"。手册 §M15.2 明令禁止
    后者，理由是所有摘要系统都逃不掉的那条：每摘要一次掉一层信息，
    三轮之后摘要和原文没关系了，而且**不会有任何报错**。
    """
    lines = [f"{i}. {m.raw}" for i, m in enumerate(cluster.members, 1)]
    body = "\n".join(lines)
    prompt = (
        "下面是同一个人在不同时间说的几句话，说的是同一件事。\n"
        "请把它们**合并成一句中文摘要**，要求：\n"
        f"- 不超过 {max_len} 字\n"
        "- 第三人称，主语用「用户」\n"
        "- 保留所有具体细节（人名、数字、地点、原因、感受）\n"
        "- 不要添加原文没有的信息，不要推测\n"
        "- 如果几句话之间有矛盾或更正，如实写明（例如「先说不吃辣，后说微辣可以」）\n"
        "\n只输出 json：{\"summary\": \"...\"}\n\n"
        f"原话：\n{body}\n"
    )
    return [{"role": "user", "content": prompt}]


def parse_summary(text: str, *, max_len: int = 80) -> str:
    """从模型输出里抠摘要。解析失败返回空串（调用方保留原摘要）。"""
    import json as _json

    t = (text or "").strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z]*\n?", "", t)
        t = re.sub(r"\n?```$", "", t).strip()
    try:
        d = _json.loads(t)
        s = str(d.get("summary") or "").strip()
    except (ValueError, AttributeError):
        # 模型没按 json 输出时，退回"取第一行去掉引号"
        s = t.splitlines()[0].strip().strip('"').strip() if t else ""
    if not s:
        return ""
    # 太长就截断——截断比"超长摘要挤占 prompt"好，但必须留痕
    if len(s) > max_len:
        s = s[:max_len - 1] + "…"
    return s


# ---------------------------------------------------------------- 主流程

def run(store: Any, session: str, *, now: int | None = None,
        dry_run: bool = False, summarizer: Any = None,
        gap_days: int = TIME_GAP_DAYS,
        pricing: dict[str, float] | None = None) -> Report:
    """跑一轮巩固。

    `summarizer` 是一个**同步**可调用：`(messages) -> (text, usage_dict)`。
    为 None 时**不重生成摘要**，只做结构合并（supersede + 关键词并集）。
    这不是降级凑数——关键词并集已经能保证检索不丢，摘要是"更好读"，
    不是"能不能找到"。

    为什么要求同步：巩固是逐簇串行的（摘要要基于合并后的结果，不能并发），
    一个事件循环就够。让每个簇各自 `asyncio.run()` 会重复建 loop，
    上千个簇时会慢得莫名其妙。CLI 那边持有一个 loop 复用（见 `_Summary`）。
    """
    import time as _time

    t0 = _time.perf_counter()
    rep = Report()

    # M18.3：过期疑问 → cold 事件。放在 clusters 判空之前——巩固不是
    # 只服务"有重复记忆的会话"，疑问过期的会话一条重复都没有，
    # 提前返回会让它们的疑问永远转不出池子。
    try:
        rep.doubts_converted = len(doubt.expire_to_memory(
            store, session=session,
            now_ts=now if now is not None else int(_time.time())))
    except Exception as exc:                # 疑问转记忆失败不阻断合并
        rep.doubts_converted = 0
        log.warning("consolidate.doubt_expire_failed",
                    extra={"fields": {"session": session, "err": str(exc)}})

    rows = [DupRow.of(d) for d in store.consolidate_rows(session, gap_days=gap_days)]
    rep.scanned = len(rows)
    rep.before = len(rows)

    clusters = find_clusters(rows, gap_days=gap_days)
    rep.clusters = len(clusters)
    rep.pairs = len(candidate_pairs(rows, gap_days))

    if not clusters:
        rep.after = len(rows)
        rep.elapsed_ms = (_time.perf_counter() - t0) * 1000
        return rep

    ts = now if now is not None else int(_time.time())

    for cl in clusters:
        master = cl.master
        slaves = [m.id for m in cl.members[1:]]
        if dry_run:
            rep.merged += len(slaves)
            rep.strong += len(slaves) if cl.strong else 0
            rep.weak += 0 if cl.strong else len(slaves)
            continue

        # ---- 摘要在写库之前算好。算完再写，避免"改了摘要但没合并"
        new_summary = ""
        tokens = 0
        cost = 0.0
        if summarizer is not None:
            try:
                text, usage = summarizer(build_summary_prompt(cl))
                new_summary = parse_summary(text)
                # 用 Span 吃 usage 再算钱，不自己写一遍公式：OpenAI 和 DeepSeek
                # 的 usage 形状不同（cached_tokens 一个在顶层、一个在
                # prompt_tokens_details 里），这个坑 telemetry 已经踩过，
                # 抄一遍必然抄漏一处，而漏掉的表现是"成本永远是 0"。
                sp = Span()
                sp.absorb_usage(usage)
                tokens = sp.prompt_tokens + sp.completion_tokens
                cost = sp.cost(pricing)
                rep.prompt_tokens += sp.prompt_tokens
                rep.completion_tokens += sp.completion_tokens
                if new_summary:
                    rep.summary_ok += 1
                else:
                    rep.summary_fail += 1
            except Exception as exc:            # 摘要失败不阻断合并
                rep.summary_fail += 1
                log.warning("consolidate.summary_failed",
                            extra={"fields": {"master": master.id, "err": str(exc)}})

        # recall_count 取 **max 不取 sum**（R-14-Gate 的交代）：
        # 求和会让一条合并了 50 次旧事的记忆直接顶到 cap，半衰期 ×2.25 白送。
        rc = max((m.recall_count for m in cl.members), default=0)

        n = store.merge_into(
            master.id, slaves,
            keywords=cl.merged_keywords(),
            summary=new_summary or None,
            recall_count=rc,
        )
        store.log_consolidation(
            session=session, master_id=master.id, member_ids=slaves,
            strong=cl.strong, score=cl.score,
            summary_old=master.summary, summary_new=new_summary or "",
            tokens=tokens, cost=cost, ts=ts,
        )
        rep.merged += n
        if cl.strong:
            rep.strong += n
        else:
            rep.weak += n
        rep.cost += cost

    rep.after = len(rows) - rep.merged
    rep.elapsed_ms = (_time.perf_counter() - t0) * 1000
    log.info("consolidate.done", extra={"fields": {
        "session": session, "merged": rep.merged, "clusters": rep.clusters}})
    return rep


# ---------------------------------------------------------------- 指标

def dup_rate(store: Any, session: str, *, gap_days: int = TIME_GAP_DAYS) -> float:
    """当前库里的"重复率"：还能被合并的事件 / 全部事件。

    定义和 `tools/probe_dup.py` 的 `residual` 一致：数"还剩多少该合没合"。
    合并做到位时这个数会降到一个稳定的小值（剩下的都是词面分不开的那种）。
    """
    rows = [DupRow.of(d) for d in store.consolidate_rows(session, gap_days=gap_days)]
    if not rows:
        return 0.0
    clusters = find_clusters(rows, gap_days=gap_days)
    extra = sum(len(c.members) - 1 for c in clusters)
    return extra / len(rows)
