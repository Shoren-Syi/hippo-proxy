"""中文时间表述 → 绝对时间戳（M5 最小实现）。

M19 会把它换成完整版（重复规则、跨时区、模糊时段"下午晚些时候"）。
现在只需要支撑一件事：**抽取器给出的 `due_hint` 能落成 plans.due_at**。
`plans.due_at` 是 NOT NULL，所以解析不出来就只能丢——这是这一层必须存在的理由。

设计原则：
  - 宁可标 `guessed=1`，不要猜得理直气壮。调用方据此决定要不要在记忆里
    加"约""大概"。
  - 只认**明确写在文本里**的成分。"明天"就是明天，不推断几点；
    没写时刻就默认 09:00 并标记 guessed。
  - 不做"下个月""年底"这种开放式推断。解析不了返回 None，让调用方跳过。

时区固定用传入的 tz（默认 Asia/Shanghai）。用 UTC 天数做加减会错一天，
这是所有中文时间解析器的第一个坑。
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

__all__ = ["parse_when", "parse_due", "parse_span", "parse_time", "ParsedTime", "TimeSpan",
           "cn_int", "LIFE_STAGE_AGES", "EVENT_ANCHORS"]

from .timeparse_base import (
    ParsedTime, _CN_DIGIT, _DAY_DEFAULT_HOUR, _DAY_WORDS, _PART_HOUR,
    _RE_DAY, _RE_HM, _RE_HOUR, _RE_MD, _RE_PART, _RE_REL_UNIT, _RE_WEEK,
    _RE_YMD, _WEEKDAY, _cn_int, _now, cn_int, parse_when,
)
from .timeparse_plan import _add_months, parse_due, parse_plan_time
from .timeparse_span import (
    ASSUME_AGE, EVENT_ANCHORS, LIFE_STAGE_AGES, TimeSpan, _month_start,
    _parse_anchor, _parse_life_stage, _span_from_months, _span_month,
    _span_season, parse_span, parse_time,
)
