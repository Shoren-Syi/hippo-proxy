"""抽取结果 Pydantic 模型与关键词清洗（M5.1）。"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .keywords import normalize_keywords

# 空的 keywords、无效摘要等都会让下游检索失效，但不该让整条事件失败
_MAX_SUMMARY = 100
_MAX_KEYWORDS = 8
_MIN_KEYWORD_LEN = 2
_MAX_KEYWORD_LEN = 12


class _Out(BaseModel):
    """模型输出的基类：忽略多余字段，不做严格类型检查。

    模型多给一个字段就 422 —— 那是拿自己的稳定性换洁癖。
    多给的字段直接丢掉，缺的用默认值，这是唯一务实的策略。
    """

    model_config = ConfigDict(extra="ignore")


def _clamp01(v: Any, default: float = 0.0) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    if f != f:  # NaN
        return default
    # 模型常把 0~1 写成 0~10（"情绪很强烈，8 分"）。1 以上按十分制换算。
    if f > 1.0:
        f = f / 10.0 if f <= 10.0 else 1.0
    return max(0.0, min(1.0, f))


class EntityRef(_Out):
    name: str
    type: Literal["person", "place", "thing", "org"] = "person"
    aliases: list[str] = Field(default_factory=list)

    @field_validator("name", mode="before")
    @classmethod
    def _name(cls, v: Any) -> str:
        return str(v or "").strip()

    @field_validator("aliases", mode="before")
    @classmethod
    def _aliases(cls, v: Any) -> list[str]:
        if not v:
            return []
        if isinstance(v, str):
            v = [v]
        return [str(x).strip() for x in v if str(x).strip()]


class EventOut(_Out):
    raw: str
    summary: str = ""
    keywords: list[str] = Field(default_factory=list)
    entities: list[EntityRef] = Field(default_factory=list)
    event_time_hint: str | None = None
    arousal: float = 0.0
    # 模型自己打的重要性（1~5）。插件只负责摘要/关键词/落库，
    # "这件事重不重要"交给模型判断——它比任何启发式都准，且不额外花钱。
    importance: int = 3
    # 关键值：数字/日期/金额/比例/专名，逐字照抄。单独存一列用于检索与渲染，
    # 不塞进摘要（摘要 40~60 字，塞满了就成流水账）。
    values: list[str] = Field(default_factory=list)
    source: Literal["user", "ai", "third"] = "user"
    # 摘要被截断的标记。由 encode 的修复回路写入，模型不该给这个字段——
    # 但它必须能穿过 parse，所以声明在这里而不是藏在别处。
    summary_truncated: int = 0
    # 修了两轮还不合格。和 truncated 分开：截断是"我们砍了"，flag 是"模型没写好"。
    summary_flagged: int = 0

    @field_validator("raw", mode="before")
    @classmethod
    def _raw(cls, v: Any) -> str:
        return str(v or "")

    @field_validator("summary", mode="before")
    @classmethod
    def _summary(cls, v: Any) -> str:
        return str(v or "").strip()[:_MAX_SUMMARY]

    @field_validator("keywords", mode="before")
    @classmethod
    def _kw(cls, v: Any) -> list[str]:
        return clean_keywords(v)

    @field_validator("arousal", mode="before")
    @classmethod
    def _arousal(cls, v: Any) -> float:
        return _clamp01(v)


class FactOut(_Out):
    key: str
    value: str
    entity: str = "用户"
    confidence: float = 0.6
    # 哪一轮说了这件事。没有证据的事实照样会写（facts 的价值在值本身），
    # 但 source_event 留空——宁可"查不到出处"，也不要指一条无关的原文。
    evidence: list[int] = Field(default_factory=list)

    @field_validator("evidence", mode="before")
    @classmethod
    def _ev(cls, v: Any) -> list[int]:
        if v is None:
            return []
        if isinstance(v, (int, str)):
            v = [v]
        out = []
        for x in v:
            try:
                out.append(int(x))
            except (TypeError, ValueError):
                continue
        return out

    @field_validator("key", "value", mode="before")
    @classmethod
    def _s(cls, v: Any) -> str:
        return str(v or "").strip()

    @field_validator("confidence", mode="before")
    @classmethod
    def _c(cls, v: Any) -> float:
        return _clamp01(v, 0.6)


# 槽位别名。开放槽位等于没有槽位：模型这次写 employer、下次写 job，
# 两条"在哪工作"就会同时 active，矛盾检测形同虚设。
# 未知槽位**保留原文**而不是丢弃——丢了它会退化成"不占槽"，
# 悄悄失去冲突检测能力，比多一个长尾槽位更糟。
_SLOT_ALIASES = {
    "job": "employer", "work": "employer", "company": "employer",
    "occupation": "employer", "workplace": "employer", "career": "employer",
    "location": "city", "live": "city", "residence": "city", "home": "city",
    "address": "city", "living": "city",
    "pets": "pet", "animal": "pet",
    "food": "diet", "eat": "diet", "taste": "diet",
    "character": "personality", "trait": "personality", "temperament": "personality",
    "speech": "style", "habit": "style", "language": "style",
    "body": "health", "illness": "health", "medical": "health",
    "hobbies": "hobby", "interest": "hobby",
    "relatives": "family", "relationship": "family",
}


class TraitOut(_Out):
    entity: str
    trait: str
    status: Literal["observed", "inferred"] = "observed"
    evidence: list[int] = Field(default_factory=list)
    # 槽位：这条特征在回答哪个问题（employer / city / pet / diet …）。
    # 同一实体同一槽位只留一条 active，"在字节" 才能被 "在创业公司" 顶掉。
    # 给不出槽位就留空——空槽位不参与冲突，不会被误伤。
    slot: str = ""

    @field_validator("slot", mode="before")
    @classmethod
    def _slot(cls, v: Any) -> str:
        s = re.sub(r"[^a-z0-9_]", "", str(v or "").strip().lower())
        return _SLOT_ALIASES.get(s, s)[:20]

    @field_validator("evidence", mode="before")
    @classmethod
    def _ev(cls, v: Any) -> list[int]:
        if not v:
            return []
        if isinstance(v, (int, str)):
            v = [v]
        out = []
        for x in v:
            try:
                i = int(x)
            except (TypeError, ValueError):
                continue
            if i >= 0:
                out.append(i)
        return out


class PlanOut(_Out):
    content: str
    due_hint: str | None = None
    recur: Literal["daily", "weekly"] | None = None

    @field_validator("recur", mode="before")
    @classmethod
    def _recur(cls, v: Any) -> str | None:
        if v in ("daily", "weekly"):
            return v
        return None


class DoubtOut(_Out):
    question: str
    confidence: float = 0.4
    impact: float = 0.5
    cost: float = 0.3

    @field_validator("confidence", "impact", "cost", mode="before")
    @classmethod
    def _c(cls, v: Any) -> float:
        return _clamp01(v, 0.5)


class AffectDelta(_Out):
    joy: float = 0
    sadness: float = 0
    anger: float = 0
    fear: float = 0
    disgust: float = 0
    surprise: float = 0

    @field_validator("joy", "sadness", "anger", "fear", "disgust", "surprise",
                     mode="before")
    @classmethod
    def _d(cls, v: Any) -> float:
        try:
            f = float(v)
        except (TypeError, ValueError):
            return 0.0
        return max(-20.0, min(20.0, f))

    def is_zero(self) -> bool:
        return all(abs(getattr(self, k)) < 0.5 for k in
                   ("joy", "sadness", "anger", "fear", "disgust", "surprise"))

    def as_dict(self) -> dict[str, float]:
        return {k: getattr(self, k) for k in
                ("joy", "sadness", "anger", "fear", "disgust", "surprise")}


class ExtractResult(_Out):
    events: list[EventOut] = Field(default_factory=list)
    facts: list[FactOut] = Field(default_factory=list)
    traits: list[TraitOut] = Field(default_factory=list)
    plans: list[PlanOut] = Field(default_factory=list)
    doubts: list[DoubtOut] = Field(default_factory=list)
    affect_delta: AffectDelta = Field(default_factory=AffectDelta)

    # M23.2：用户对 AI 上一轮**自主动作**的反馈。空串 = 没表态。
    # 只收"针对 AI 做过的事"的评价——"今天真热"不是反馈，
    # "你昨天改我配置这事很烦"才是。判据写在提示词里，模型来判。
    neg_feedback: str = ""
    pos_feedback: str = ""

    @field_validator("neg_feedback", "pos_feedback", mode="before")
    @classmethod
    def _fb(cls, v: Any) -> str:
        """超长截断，不报错。反馈只是"信号"不是记忆正文，截短不影响结算，
        留着长文本反而会让后续相关度计算被无关内容稀释。"""
        if v is None:
            return ""
        return str(v).strip()[:120]

    @field_validator("events", "facts", "traits", "plans", "doubts", mode="before")
    @classmethod
    def _list(cls, v: Any) -> list:
        """模型很喜欢给 null。null 和 [] 在这里是同一件事。"""
        return v if isinstance(v, list) else []

    @field_validator("affect_delta", mode="before")
    @classmethod
    def _aff(cls, v: Any) -> Any:
        return v if isinstance(v, dict) else {}

    def is_empty(self) -> bool:
        # M23.2 起，只有一句反馈也算"有内容"：它不改记忆，但要结算账簿。
        return not (self.events or self.facts or self.traits or self.plans
                    or self.doubts or self.neg_feedback or self.pos_feedback)

    def counts(self) -> dict[str, int]:
        return {
            "n_events": len(self.events), "n_facts": len(self.facts),
            "n_traits": len(self.traits), "n_plans": len(self.plans),
            "n_doubts": len(self.doubts),
        }


# ---------------------------------------------------------------- 关键词清洗
# 这些词出现在 keywords 里等于噪声：检索时会命中一切，等于什么都没命中
_EMPTY_WORDS = {
    "事情", "问题", "那个", "这个", "一些", "什么", "东西", "情况", "方面",
    "时候", "地方", "感觉", "觉得", "可能", "应该", "然后", "现在", "今天",
    "用户", "对话", "内容", "信息", "相关", "进行", "一个", "一下", "有点",
}


def clean_keywords(value: Any) -> list[str]:
    """解析期的关键词清洗：只做机械归一化。

    策略清洗（停用词/空词/上限 8/实体名保护）在 persist 里做——
    那时才知道这一段对话里有哪些实体名，才能保住"猫"这种单字实体。
    """
    return normalize_keywords(value)
