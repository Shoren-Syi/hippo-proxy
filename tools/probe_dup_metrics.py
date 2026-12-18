"""重复判定探针指标与相似度函数。"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

# ---------------------------------------------------------------- 真机库标注
#
# 写死在代码里而不是外置 json：这份标注是**针对真机库那 44 条**的，
# 换个库就失效。写死至少会在换库时让人看见"这个 id 不存在"的报错，
# 而不是悄悄拿一份对不上的标注去算指标。

REDUNDANT: list[tuple[list[int], str]] = [
    ([6, 26, 27, 28, 29, 30], "同一件事：用户不吃辣"),
    ([11, 12, 13], "同一件事：被老板当众骂"),
]

COMPLEMENTARY: list[tuple[list[int], str]] = [
    ([16, 17], "自我介绍：公司职级 / 技术栈"),
    ([36, 37], "老王小李来北京：这事本身 / 怎么来的"),
]

MUST_NOT: list[tuple[list[int], str]] = [
    ([31, 32], "更正：朝阳 → 海淀"),
    ([33, 34], "更正：二十八 → 二十九"),
    ([14, 15], "状态变化：想辞职 → 先忍着"),
    ([6, 7], "矛盾：一点辣都受不了 / 微辣还行"),
    ([26, 28], "同一事实的不同侧重点，措辞差异大"),
]


@dataclass
class Row:
    id: int
    kw: set[str]
    summary: str
    raw: str
    event_time: int
    weight: float = 0.5
    truth: str | None = None


def load_db(db: str) -> list[Row]:
    c = sqlite3.connect(db)
    c.row_factory = sqlite3.Row
    out = []
    for r in c.execute(
        "SELECT id, keywords, summary, raw, event_time, weight FROM events "
        "WHERE kind = 'event' AND superseded_by IS NULL AND archived = 0"
    ):
        out.append(Row(
            id=r["id"], kw=set((r["keywords"] or "").split()),
            summary=r["summary"] or "", raw=r["raw"] or "",
            event_time=r["event_time"], weight=r["weight"],
        ))
    c.close()
    return out


def load_jsonl(path: str) -> list[Row]:
    out = []
    for i, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines()):
        if not line.strip():
            continue
        d = json.loads(line)
        out.append(Row(
            id=i + 1, kw=set(d.get("keywords") or []),
            summary=d.get("summary") or "", raw=d.get("raw") or "",
            event_time=int(d["ts"]), truth=d.get("truth"),
        ))
    return out


# ---------------------------------------------------------------- 相似度

def jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def coverage(a: set, b: set) -> float:
    """分母取小的那个。**这是 M12 的 D75 结论，不是新发明**。

    「A 说得多、B 说得少」是重复的典型形状：第二次提到往往更简短。
    用并集当分母等于惩罚"第一次说得详细"，方向正好反了。
    """
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def trigrams(s: str) -> set[str]:
    s = "".join(ch for ch in s if ch.strip())
    if len(s) < 3:
        return {s} if s else set()
    return {s[i:i + 3] for i in range(len(s) - 2)}


def bigrams(s: str) -> set[str]:
    s = "".join(ch for ch in s if ch.strip())
    if len(s) < 2:
        return {s} if s else set()
    return {s[i:i + 2] for i in range(len(s) - 1)}


# ---------------------------------------------------------------- 判据

def manual(a: Row, b: Row) -> float:
    """手册公式。"""
    return jaccard(a.kw, b.kw) * 0.6 + jaccard(trigrams(a.summary), trigrams(b.summary)) * 0.4


def kw_jac(a: Row, b: Row) -> float:
    return jaccard(a.kw, b.kw)


def kw_cov(a: Row, b: Row) -> float:
    return coverage(a.kw, b.kw)


def raw_tri(a: Row, b: Row) -> float:
    return jaccard(trigrams(a.raw), trigrams(b.raw))


def raw_cov(a: Row, b: Row) -> float:
    return coverage(bigrams(a.raw), bigrams(b.raw))


def _chars(text: str) -> set[str]:
    """去虚词后的字集合。

    用「字」不用「词」也不用「bigram」：bigram 一换语序就掉（"我吃辣"
    vs "辣我吃"共享 0 个 bigram），而字是最稳的单位；去虚词是因为
    "我/的/了/不/一/点/都" 这类字在任何两句中文里都会撞上，
    留着它们等于把"文本长度"当成了相似度。
    """
    from hippo.core.keywords import STOPWORDS
    return {ch for ch in text if ch.strip() and ch not in STOPWORDS
            and not ch.isascii()}


def char_cos(a: Row, b: Row) -> float:
    """去虚词字集的余弦相似度。

    为什么是余弦不是覆盖率：覆盖率的 min 分母会被「一句长一句短」骗到。
    实测 `我吃辣会胃疼，所以基本不碰`(7 实词) 与 `我不喝冰的，胃不好`(4 实词)
    共享一个"胃"，覆盖率给出 1/4 = 0.25（勉强），余弦给出 1/√28 = 0.19（明确低）。
    而同话题的 `真的，我一点辣都吃不了` vs `我吃不了辣，一点都受不了`
    覆盖率 3/3、余弦 3/√12 = 0.87，两边都高。

    这个判据是在量完 kw_cov 的连锁问题之后加的：kw_cov 会把
    「住朝阳 → 更正为海淀 → 搬家到海淀」串成 5 条（共享"居住"和"海淀"
    各 1 个词就够 0.5），而 char_cos 在这两对上分别是 0.00 和 0.13。
    """
    ca, cb = _chars(a.raw), _chars(b.raw)
    if not ca or not cb:
        return 0.0
    return len(ca & cb) / (len(ca) * len(cb)) ** 0.5


def cov_strict(a: Row, b: Row) -> float:
    """小样本时要求完全包含的覆盖率。

    这是量出"误合并全是 2 词共享 1 个"之后加的。规则：

        raw 完全一样            → 1.0（同一句话写了三遍，没有争议）
        词数少的一方 ≥3         → 覆盖率（和 kw_cov 一样）
        词数少的一方 =2         → 必须完全包含（1.0），否则 0

    为什么卡在 m=2：抽取器给 2 个关键词时，"共享 1 个"就是 0.5，
    而 0.5 落在任何合理阈值上都会过线。此时**共享 1 个词根本不是证据**——
    实测的 5 个误合并（住朝阳/改海淀、不喝冰的/不吃辣、年终奖/先忍着、
    微信群吵/搬工位吵、加班九点/开会加班）全是这个形状：
    两条各只有 2 个词，撞上 1 个，而那个词往往是"吵""加班""忌口"这种泛词。

    代价：真重复里也有 2 词共享 1 个的（"北大人民医院复查" vs "医院复查"），
    会被一起挡掉。**这是明知会漏、选择不漏错的取舍**——漏合并只是效率问题，
    错合并是不可逆的信息损坏。
    """
    if a.raw.strip() == b.raw.strip():
        return 1.0
    m = min(len(a.kw), len(b.kw))
    if m < 2:
        return 0.0
    s = len(a.kw & b.kw)
    c = s / m
    if m == 2:
        return c if s == 2 else 0.0
    return c


def blend(a: Row, b: Row) -> float:
    """关键词覆盖率与字余弦的几何平均。

    不用加权和：两个判据各有各的失效方式（kw_cov 被单个共享泛词抬高，
    char_cos 被"都是短句"抬高），加权和会让任一方单独就把分拉过线。
    几何平均要求**两边都过**，正是想要的。
    """
    k = kw_cov(a, b)
    c = char_cos(a, b)
    if k <= 0 or c <= 0:
        return 0.0
    return (k * c) ** 0.5


def mix(a: Row, b: Row) -> float:
    """关键词覆盖率为主，原文 bigram 覆盖率为辅。

    权重 0.7/0.3 而不是 0.5/0.5：关键词是**抽取器给的标签**，比原文更稳
    （原文里"我""那个"这类字占掉大量 bigram，且措辞一换就掉）；
    但只看关键词会在"关键词只交 1 个"时给出 0.5 的虚高分，
    原文重叠能压住这种误判。
    """
    return kw_cov(a, b) * 0.7 + raw_cov(a, b) * 0.3


CRITERIA = {
    "manual": manual,
    "kw_jac": kw_jac,
    "kw_cov": kw_cov,
    "raw_tri": raw_tri,
    "raw_cov": raw_cov,
    "mix": mix,
    "char_cos": char_cos,
    "blend": blend,
    "cov_strict": cov_strict,
}
