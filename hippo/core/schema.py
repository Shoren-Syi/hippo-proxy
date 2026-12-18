"""抽取结果 schema 与模型输出校验（M5.1）。

注意区分两个 models：
  - `core/models.py`  —— 数据库行。字段与列一一对应，不做任何"聪明"的修正。
  - `core/schema.py`  —— **LLM 的输出**。模型会给你 0.85 写成 8.5、给 null、
                         给 markdown 围栏、给你三句寒暄再给 JSON。
                         所以这里每一层都要能兜住。

三件事：
  1. `ExtractResult` —— 把模型的自由发挥收敛成确定的形状。
  2. `parse_result()` —— 从"好的，以下是结果：\n```json\n{...}\n```\n希望有帮助"里挖出 JSON。
  3. `anchor_raw()` —— **raw 逐字校验**。模型最爱"顺手润色"，
     而原文是唯一真相源。锚不上的条目宁可丢弃，不可入库。

第 3 条是这一层最重要的东西。没有它，三个月后你会看到 AI 笃定地引用
一句用户从未说过的话，而且查不出来是哪一步编的。
"""

from __future__ import annotations

import json
import re
import unicodedata
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .keywords import normalize_keywords

__all__ = [
    "EntityRef", "EventOut", "FactOut", "TraitOut", "PlanOut", "DoubtOut",
    "AffectDelta", "ExtractResult", "parse_result", "anchor_raw",
    "clean_keywords", "render_prompt", "PROMPT_TEMPLATE",
]

from .schema_models import (
    AffectDelta, DoubtOut, EntityRef, EventOut, ExtractResult,
    FactOut, PlanOut, TraitOut, _EMPTY_WORDS, _MAX_KEYWORD_LEN,
    _MAX_KEYWORDS, _MAX_SUMMARY, _MIN_KEYWORD_LEN, _Out, _SLOT_ALIASES,
    _clamp01, clean_keywords,
)

# ---------------------------------------------------------------- 解析
_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)


class ParseError(ValueError):
    """模型输出不是可用的 JSON。带上原始片段，方便日志里直接看。"""

    def __init__(self, message: str, raw: str = ""):
        super().__init__(message)
        self.raw = raw
        self.head = (raw or "")[:200]


def _extract_json_text(text: str) -> str:
    """从任意包裹里挖出 JSON 主体。

    模型的实际输出长这样（三种都见过）：
        1. {"events": [...]}
        2. ```json\\n{"events": [...]}\\n```
        3. 好的，以下是抽取结果：\\n{"events": [...]}\\n希望对你有帮助。
    """
    t = (text or "").strip()
    if not t:
        raise ParseError("空输出", t)

    m = _FENCE.search(t)
    if m:
        t = m.group(1).strip()

    if t.startswith("{") and t.endswith("}"):
        return t

    # 找最外层的 { ... }：用括号计数，不靠 rfind，避免尾部还有别的对象
    start = t.find("{")
    if start < 0:
        raise ParseError("输出里没有 JSON 对象", t)
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(t)):
        ch = t[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return t[start:i + 1]
    raise ParseError("JSON 对象没有闭合（多半是被 max_tokens 截断）", t)


def parse_result(text: str) -> ExtractResult:
    """模型输出 → ExtractResult。失败抛 ParseError（调用方据此重试）。"""
    body = _extract_json_text(text)
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise ParseError(f"JSON 解析失败: {exc}", text) from exc
    if not isinstance(data, dict):
        raise ParseError(f"顶层不是对象，是 {type(data).__name__}", text)
    try:
        return ExtractResult.model_validate(data)
    except Exception as exc:  # noqa: BLE001 - pydantic 的报错类型太杂
        raise ParseError(f"schema 校验失败: {exc}", text) from exc


# ---------------------------------------------------------------- raw 锚定
def _norm_map(s: str) -> tuple[str, list[int]]:
    """归一化并记录"每个归一化字符来自原文第几个字符"。

    NFKC 把全角转半角（"８点"→"8点"），空白全部丢弃。
    丢弃空白是有意的：模型经常把"我 昨天 去了"重排成"我昨天去了"，
    这在语义上没变，在字节上变了。我们要接受这种，但要能映射回原文。
    """
    chars: list[str] = []
    idx: list[int] = []
    for i, ch in enumerate(s):
        for c in unicodedata.normalize("NFKC", ch):
            if c.isspace():
                continue
            chars.append(c)
            idx.append(i)
    return "".join(chars), idx


def anchor_raw(raw: str, source: str) -> str | None:
    """把模型给的 raw 对回原文，返回**原文中的片段**；对不上返回 None。

    只做两级，不做模糊匹配（相似度 0.9 也不做）：
      1. 原样是子串 → 直接用
      2. 归一化后是子串 → 映射回原文切片

    为什么不做相似度：一旦允许"差不多就算"，模型润色过的句子就会入库，
    而"原文是唯一真相源"这条原则就废了——你无法再区分哪句是用户说的、
    哪句是模型替用户说的。**能锚定才入库，锚不上就丢弃，丢的是内容不是真相。**
    """
    raw = (raw or "").strip()
    if not raw or not source:
        return None

    if raw in source:
        return raw

    n_raw, _ = _norm_map(raw)
    if len(n_raw) < 2:
        return None
    n_src, pos = _norm_map(source)
    i = n_src.find(n_raw)
    if i < 0:
        return None
    return source[pos[i]: pos[i + len(n_raw) - 1] + 1]


# ---------------------------------------------------------------- prompt
PROMPT_TEMPLATE = """你是记忆编码器，不是对话参与者。
（模板文件：hippo/data/prompts/extract.md，这里是加载失败时的兜底）

已知人物：<<KNOWN_ENTITIES>>
当前时间：<<NOW_HINT>>

对话：
<<CONVERSATION>>

只输出一个 json 对象，字段：events / facts / traits / plans / doubts /
affect_delta / neg_feedback / pos_feedback。
raw 必须逐字复制用户原话。没有内容就给空数组，反馈留空字符串。
"""

_TEMPLATE_PATH_NAME = "prompts/extract.md"


def load_template() -> str:
    from ..config import DATA_DIR

    p = DATA_DIR / _TEMPLATE_PATH_NAME
    try:
        return p.read_text(encoding="utf-8")
    except OSError:
        return PROMPT_TEMPLATE


def render_prompt(
    conversation: str,
    *,
    known_entities: str = "（暂无）",
    now_hint: str = "",
    template: str | None = None,
) -> str:
    """渲染 prompt。

    **用 replace 不用 str.format**：对话内容里出现一个 `{` 就会让 format 崩，
    而用户完全可能说"我写了个 {x} 的模板"。这种崩溃发生在生产环境，
    表现是"抽取随机失败"，最难查。
    """
    tpl = load_template() if template is None else template
    if "<<FACT_KEYS>>" in tpl:
        # 词表来自 data/fact_keys.yaml，不在 prompt 里写死：
        # 扩词表是改数据，不是改 prompt，两条路分开才不会互相打架。
        from .facts import load_keys

        tpl = tpl.replace("<<FACT_KEYS>>", load_keys().prompt_block())
    return (tpl
            .replace("<<KNOWN_ENTITIES>>", known_entities or "（暂无）")
            .replace("<<NOW_HINT>>", now_hint or "（未知）")
            .replace("<<CONVERSATION>>", conversation or "（空）"))
