"""中文时间点解析（M5 最小实现）。"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

_CN_DIGIT = {
    "零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}

_DAY_WORDS = {
    "今天": 0, "今日": 0, "今晚": 0, "今早": 0, "今儿": 0,
    "明天": 1, "明日": 1, "明早": 1, "明晚": 1, "明儿": 1,
    "后天": 2, "大后天": 3, "昨天": -1, "前天": -2, "大前天": -3,
}

# "今晚"这类词自带时段含义。不处理的话会被默认成早上 9 点——
# 用户说"今晚提醒我"，21 点才提醒，等于没提醒。
_DAY_DEFAULT_HOUR = {"今晚": 20, "明晚": 20, "今早": 8, "明早": 8,
                     "今儿": 9, "明儿": 9}

_WEEKDAY = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
            "日": 7, "天": 7, "七": 7}

_PART_HOUR = {
    "凌晨": 0, "早上": 0, "早晨": 0, "上午": 0, "中午": 12,
    "下午": 12, "傍晚": 12, "晚上": 12, "夜里": 12, "深夜": 12, "半夜": 12,
}

_RE_DAY = re.compile("|".join(sorted(_DAY_WORDS, key=len, reverse=True)))
# 前缀里必须有"上/上上"。漏了它们，"上周三"会被当成"最近的周三"（除非今天是周三，
# 否则就是未来），事件时间往前错一周。这个 bug 不会报错，只会让"上周"的事出现在下周。
_RE_WEEK = re.compile(r"(上上|下下|上|下|这|本)?(?:周|星期|礼拜)([一二三四五六日天七])")
_RE_YMD = re.compile(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})[日号]?")
_RE_MD = re.compile(r"(\d{1,2})月(\d{1,2})[日号]")
_RE_HM = re.compile(r"(\d{1,2})[:：](\d{2})")
_RE_HOUR = re.compile(r"(\d{1,2}|[零一二两三四五六七八九十]{1,3})\s*(?:点|时)")
_RE_PART = re.compile("|".join(sorted(_PART_HOUR, key=len, reverse=True)))
_RE_REL_UNIT = re.compile(r"(\d+|[一二两三四五六七八九十]+)\s*(分钟|小时|钟头|天|周|星期|月)后")


class ParsedTime:
    __slots__ = ("ts", "precision", "guessed", "matched")

    def __init__(self, ts: int, precision: str, guessed: int, matched: str):
        self.ts = ts
        self.precision = precision      # minute / hour / day
        self.guessed = guessed          # 1 = 有猜测成分
        self.matched = matched

    def __repr__(self) -> str:  # pragma: no cover
        return (f"<ParsedTime {datetime.fromtimestamp(self.ts)} "
                f"{self.precision} guessed={self.guessed} {self.matched!r}>")


def cn_int(s: str) -> int | None:
    s = s.strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    if s in _CN_DIGIT:
        return _CN_DIGIT[s]
    if "十" in s:
        head, _, tail = s.partition("十")
        tens = _CN_DIGIT.get(head, 1) if head else 1
        ones = _CN_DIGIT.get(tail, 0) if tail else 0
        return tens * 10 + ones
    return None


# 旧名保留：M5 的代码里还有引用，改名不该顺手制造一处 ImportError。
_cn_int = cn_int


def _now(base: datetime | None, tz: str) -> datetime:
    if base is not None:
        return base
    try:
        return datetime.now(ZoneInfo(tz or "Asia/Shanghai"))
    except Exception:  # noqa: BLE001
        return datetime.now()


def parse_when(hint: str, *, base: datetime | None = None,
               tz: str = "Asia/Shanghai",
               default_hour: int = 9) -> ParsedTime | None:
    """解析中文时间表述。解析不了返回 None。

    `base` 只给测试用（固定"现在"），生产传 None。
    """
    text = (hint or "").strip()
    if not text:
        return None
    now = _now(base, tz)
    guessed = 0
    day: datetime | None = None
    precision = "day"
    hit: list[str] = []

    # ---- 1. 绝对日期：2026-11-05 / 11月5日
    m = _RE_YMD.search(text)
    if m:
        try:
            day = now.replace(year=int(m.group(1)), month=int(m.group(2)),
                              day=int(m.group(3)), hour=0, minute=0,
                              second=0, microsecond=0)
            hit.append(m.group(0))
        except ValueError:
            return None
    if day is None:
        m = _RE_MD.search(text)
        if m:
            try:
                cand = now.replace(month=int(m.group(1)), day=int(m.group(2)),
                                   hour=0, minute=0, second=0, microsecond=0)
            except ValueError:
                return None
            # 已经过去的月日 → 认为说的是明年
            if cand.date() < now.date():
                cand = cand.replace(year=cand.year + 1)
            day = cand
            hit.append(m.group(0))

    # ---- 2. 周几：下周三 / 周五
    if day is None:
        m = _RE_WEEK.search(text)
        if m:
            prefix, wd_ch = m.group(1) or "", m.group(2)
            target = _WEEKDAY.get(wd_ch)
            if target is None:
                return None
            today_wd = now.isoweekday()
            delta = target - today_wd
            if prefix in ("下", "下下"):
                delta += 7 * (2 if prefix == "下下" else 1)
            elif prefix == "上上":
                delta -= 14
            elif prefix == "上":
                # "上周三"永远在过去，减 7 天不用判断方向。
                # 原来没有这个分支，"上周三"落到下面的 else，被当成"未来最近的那个周三"——
                # 于是用户说上周三，事件被记到下周。差了整整 13 天。
                delta -= 7
            elif prefix in ("这", "本"):
                if delta < 0:
                    delta += 7
            else:
                # 只说"周三"：本周还没到就是本周，过了就是下周
                if delta < 0:
                    delta += 7
            day = (now + timedelta(days=delta)).replace(
                hour=0, minute=0, second=0, microsecond=0)
            hit.append(m.group(0))

    # ---- 3. 相对日：明天 / 后天
    if day is None:
        m = _RE_DAY.search(text)
        if m:
            delta = _DAY_WORDS[m.group(0)]
            day = (now + timedelta(days=delta)).replace(
                hour=0, minute=0, second=0, microsecond=0)
            hit.append(m.group(0))

    # ---- 4. 相对量：3小时后 / 两天后
    if day is None:
        m = _RE_REL_UNIT.search(text)
        if m:
            n = cn_int(m.group(1))
            unit = m.group(2)
            if n is not None:
                if unit in ("分钟",):
                    return ParsedTime(int((now + timedelta(minutes=n)).timestamp()),
                                      "minute", 0, m.group(0))
                if unit in ("小时", "钟头"):
                    return ParsedTime(int((now + timedelta(hours=n)).timestamp()),
                                      "hour", 0, m.group(0))
                days = n * (1 if unit == "天" else 7 if unit in ("周", "星期") else 30)
                day = (now + timedelta(days=days)).replace(
                    hour=0, minute=0, second=0, microsecond=0)
                hit.append(m.group(0))

    # ---- 5. 时刻
    hour: int | None = None
    minute = 0
    m = _RE_HM.search(text)
    if m:
        hour, minute = int(m.group(1)), int(m.group(2))
        precision = "minute"
        hit.append(m.group(0))
    else:
        m = _RE_HOUR.search(text)
        if m:
            hour = cn_int(m.group(1))
            if hour is None or hour > 24:
                return None
            precision = "hour"
            hit.append(m.group(0))
            if "半" in text[m.end():m.end() + 2]:
                minute = 30
                precision = "minute"

    # ---- 6. 时段词修正 12 小时制
    part = _RE_PART.search(text)
    if part:
        hit.append(part.group(0))
        if hour is not None:
            base_h = _PART_HOUR[part.group(0)]
            if base_h == 12 and hour < 12:
                hour += 12
            elif base_h == 0 and hour == 12:
                hour = 0

    # ---- 7. 拼装
    if day is None and hour is None:
        # 只有"下个月"这种，解析不了
        return None

    if day is None:
        # 只有时刻：今天；已经过了就顺延到明天
        cand = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if cand <= now:
            cand += timedelta(days=1)
            guessed = 1
        return ParsedTime(int(cand.timestamp()), precision, guessed, "".join(hit))

    if hour is None:
        hour = next((h for w, h in _DAY_DEFAULT_HOUR.items() if w in text), default_hour)
        guessed = 1
        precision = "day"

    try:
        final = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
    except ValueError:
        return None
    return ParsedTime(int(final.timestamp()), precision, guessed, "".join(hit))
