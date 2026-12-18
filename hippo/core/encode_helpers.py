"""抽取调用辅助函数与降级拼装（M5.2）。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from ..config import Config
from ..log import get_logger
from .schema import ExtractResult
from .summary import REPAIR_HEAD, repair_block, scan, truncate

log = get_logger("encode")

_RETRY_HINT = (
    "你上一次的输出不是合法的 json（或者 JSON 没闭合）。"
    "请只输出一个 json 对象，不要任何解释、不要 markdown 围栏。"
)

def _apply_repair(res: ExtractResult, text: str) -> int:
    """把修复结果写回 events。返回应用了几条。

    下标用的是模型输出的下标（和 evidence 同一套），所以只认**在原范围内**的 idx：
    模型偶尔会给出超出范围的编号（比如凭空写个 [9]），
    直接索引会抛 IndexError，把一次成功的抽取变成降级。
    """
    import json as _json

    try:
        data = _json.loads(_strip_fence(text))
    except ValueError:
        return 0
    items = data.get("summaries")
    if not isinstance(items, list):
        return 0

    applied = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            idx = int(item.get("i"))
        except (TypeError, ValueError):
            continue
        summary = item.get("summary")
        if not (0 <= idx < len(res.events)) or not isinstance(summary, str):
            continue
        s = summary.strip()
        if not s:
            continue
        res.events[idx].summary = s
        applied += 1
    return applied


def _strip_fence(text: str) -> str:
    t = (text or "").strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[-1]
        if t.rstrip().endswith("```"):
            t = t.rstrip()[:-3]
    return t.strip()


class _BadResponse(Exception):
    """上游回了 200，但响应体不是我们要的形状。"""


def _cached_of(usage: dict[str, Any]) -> int:
    """缓存命中的前缀 token 数。两个上游两种写法，都要认。

    DeepSeek: prompt_cache_hit_tokens
    mimo:     prompt_tokens_details.cached_tokens
    未命中时 mimo 的 prompt_tokens_details 是 **null**（不是 {}），
    所以这里必须 or {} 兜一次。
    """
    v = usage.get("prompt_cache_hit_tokens")
    if v:
        return int(v)
    details = usage.get("prompt_tokens_details") or {}
    return int(details.get("cached_tokens") or 0)


def _reasoning_of(usage: dict[str, Any]) -> int:
    details = usage.get("completion_tokens_details") or {}
    return int(details.get("reasoning_tokens") or 0)


def _endpoint(base_url: str) -> str:
    base = base_url.rstrip("/")
    if not base.endswith("/v1"):
        base += "/v1"
    return base + "/chat/completions"


def _short(text: str, n: int = 200) -> str:
    return (text or "").replace("\n", " ")[:n]


def _now_hint(tz: str) -> str:
    """给模型的当前时间。

    只给到"周几 + 日期 + 时段"，不给精确到分：
    精确时间对抽取没用，而模型看到"22:47"会开始算"那是几小时前"，
    然后自己换算相对时间——这正是规则 8 明令禁止的事。
    """
    from datetime import datetime
    from zoneinfo import ZoneInfo

    try:
        now = datetime.now(ZoneInfo(tz or "Asia/Shanghai"))
    except Exception:  # noqa: BLE001 - tz 写错不该让抽取挂掉
        now = datetime.now()
    week = "一二三四五六日"[now.weekday()]
    hour = now.hour
    part = ("凌晨" if hour < 6 else "早上" if hour < 9 else "上午" if hour < 12
            else "中午" if hour < 14 else "下午" if hour < 18
            else "晚上" if hour < 23 else "深夜")
    return f"{now:%Y-%m-%d}（周{week}）{part}"


# ---------------------------------------------------------------- 降级
def degrade_event_text(window: Window, tokens: Sequence[str] = ()) -> dict[str, Any]:
    """降级时写进 events 的那一条。纯函数，方便测试。

    raw 用整个窗口的对话原文（带角色前缀），summary 留空——
    宁可检索不到，也不要用模型编的摘要冒充原文。
    """
    raw = window.text()
    if not raw.strip():
        raw = f"[窗口 {window.start_idx}-{window.end_idx} 无内容]"
    return {
        "raw": raw,
        "summary": "",
        "keywords": list(tokens)[:8],
        "tier": 3,
        "w0": 0.15,
        "arousal": 0.0,
        "kind": "raw",
    }



def _load_coding_addendum() -> str:
    """代码任务专用补充提示词；文件不存在就退回空串（不影响主链路）。"""
    from pathlib import Path

    path = Path(__file__).resolve().parent.parent / "data" / "prompts" / "extract_coding.md"
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""
