"""计划提醒与到期时间解析（M19）。"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .timeparse_base import ParsedTime, _now, cn_int, parse_when

#      用户说错了就是复述历史——两种都不该落库硬触发，反问一次。
#   3. 事件解析失败可以降级成"无时间的事件"，计划解析失败没法降级
#      （due_at NOT NULL）——必须反问，见 persist 的 doubts 落库。

_RE_RECUR_DAILY = re.compile("每天|天天|每日")
_RE_RECUR_WEEKLY = re.compile("每周|每星期|每礼拜")

# ---- 计划专用的粗粒度日期（M26 评测暴露）
#
# 为什么不在 parse_when 里加：parse_when 是**事件**时间解析器，它服务
# 的是"这句话发生在什么时候"。`下个月十号` 当事件时间说得通，但当计划
# 时间时必须额外检查"是不是已经过去了"——两套语义混在一个函数里，
# 迟早有人拿事件分支去解析计划。
#
# 更直接的原因：`下个月十号早上八点` 在 parse_when 里会走"只有时刻"
# 分支，得到**明天早上八点**。它匹配到了"八点"，把"下个月十号"当成了
# 无关的修饰语。这是 M26 语料实测出来的：搬家计划本该落在 40 天后，
# 实际落在第二天，会提前一个月提醒用户搬家。
_RE_PLAN_MONTH_DAY = re.compile(
    r"(上上|下下|上|下|这|本)?个?月(初|[一二三四五六七八九十\d]{1,3})[日号]")
_RE_PLAN_NEXT_YEAR_MD = re.compile(
    r"明年\s*([一二三四五六七八九十\d]{1,2})\s*月")
_RE_PLAN_MD = re.compile(r"([一二三四五六七八九十\d]{1,2})\s*月")
_RE_PLAN_YEAR_END = re.compile("年底|年末|今年底|今年年底")
_RE_PLAN_YEAR_AFTER = re.compile(r"([一二两三四五六七八九十\d]+)\s*年后")
# "这句话里有个远期日期词"的粗判据，只用来防止 parse_when 只抓到时刻
# 必须是原生字符串：非原生字符串里的 \d 在 3.12 会报 SyntaxWarning，
# 未来版本直接变 SyntaxError（实测打包运行时日志里就刷了这条警告）。
_RE_PLAN_FAR = re.compile(r"下个?月|下下个?月|明年|年底|年后|[一二三四五六七八九十\d]{1,2}\s*月")

def _add_months(dt: datetime, n: int) -> datetime:
    """加月并夹到月末。1/31 + 1 月 = 2/28，不是 3/3。"""
    total = dt.year * 12 + (dt.month - 1) + n
    y, m = divmod(total, 12)
    m += 1
    for day in (dt.day, 30, 29, 28):
        try:
            return dt.replace(year=y, month=m, day=min(day, dt.day))
        except ValueError:
            continue
    return dt


def parse_plan_time(hint: str, *, base: datetime | None = None,
                    tz: str = "Asia/Shanghai",
                    default_hour: int = 9) -> ParsedTime | None:
    """计划专用：`下个月十号` / `十月` / `年底` / `两年后`。

    只在 parse_when 失败后兜底，所以不需要覆盖 parse_when 已有的能力——
    它要做的是那些"模型爱说、但事件解析器不认识"的粗粒度表达。
    """
    text = (hint or "").strip()
    if not text:
        return None
    now = _now(base, tz)

    m = _RE_PLAN_MONTH_DAY.search(text)
    if m:
        rel, day_s = m.group(1) or "这", m.group(2)
        if day_s == "初":
            day = 1
        else:
            day = cn_int(day_s)
        if day and 1 <= day <= 31:
            shift = {"上上": -2, "上": -1, "这": 0, "本": 0,
                     "下": 1, "下下": 2}.get(rel, 0)
            d = _add_months(now.replace(day=1), shift)
            try:
                due = d.replace(day=day, hour=default_hour, minute=0,
                                second=0, microsecond=0)
            except ValueError:      # 2月30日这种
                return None
            return ParsedTime(int(due.timestamp()), "day", 1, m.group(0))
        return None

    m = _RE_PLAN_YEAR_END.search(text)
    if m:
        due = now.replace(month=12, day=31, hour=default_hour,
                          minute=0, second=0, microsecond=0)
        return ParsedTime(int(due.timestamp()), "day", 0, m.group(0))

    m = _RE_PLAN_YEAR_AFTER.search(text)
    if m:
        n = cn_int(m.group(1))
        if n and 1 <= n <= 20:
            try:
                due = now.replace(year=now.year + n)
            except ValueError:      # 2/29
                due = now.replace(year=now.year + n, day=28)
            return ParsedTime(int(due.timestamp()), "day", 1, m.group(0))

    m = _RE_PLAN_NEXT_YEAR_MD.search(text)
    if m:
        mm = cn_int(m.group(1))
        if mm and 1 <= mm <= 12:
            due = now.replace(year=now.year + 1, month=mm, day=1,
                              hour=default_hour, minute=0, second=0, microsecond=0)
            return ParsedTime(int(due.timestamp()), "month", 1, m.group(0))

    m = _RE_PLAN_MD.search(text)
    if m:
        mm = cn_int(m.group(1))
        if mm and 1 <= mm <= 12:
            # "十月" 在 1 月说 = 今年 10 月；在 11 月说 = 明年 10 月。
            # 计划不能落过去，所以跨年要顺延。
            year = now.year + (1 if mm < now.month else 0)
            due = now.replace(year=year, month=mm, day=1, hour=default_hour,
                              minute=0, second=0, microsecond=0)
            return ParsedTime(int(due.timestamp()), "month", 1, m.group(0))
    return None


def parse_due(hint: str, *, base: datetime | None = None,
              tz: str = "Asia/Shanghai",
              default_hour: int = 9) -> tuple[ParsedTime | None, str | None]:
    """计划表述 → (ParsedTime, recur)。

    recur 由文本检测（"每天"→daily / "每周X"→weekly），与模型给的
    PlanOut.recur 互相独立——调用方取两者中更明确的那个（模型优先）。
    解析不出来或解析出过去时刻 → (None, recur)，recur 照常返回：
    就算时间没说清，"这是个每天的事"这个信息也不该丢。
    """
    text = (hint or "").strip()
    if not text:
        return None, None

    if _RE_RECUR_DAILY.search(text):
        recur = "daily"
    elif _RE_RECUR_WEEKLY.search(text):
        recur = "weekly"
    else:
        recur = None

    parsed = parse_when(text, base=base, tz=tz, default_hour=default_hour)

    # parse_when 能解析，但它可能只抓住了句子里的**时刻**而丢掉了日期：
    # "下个月十号早上八点" → 明天八点。判据是"解析结果离今天不到两天，
    # 而原句里明明有月/年底/年后这类远期词"——这时候宁可信计划解析器。
    if parsed is not None and _RE_PLAN_FAR.search(text):
        loose = parse_plan_time(text, base=base, tz=tz, default_hour=default_hour)
        if loose is not None and loose.ts > parsed.ts + 86400:
            parsed = loose
    if parsed is None:
        parsed = parse_plan_time(text, base=base, tz=tz, default_hour=default_hour)
    if parsed is None:
        return None, recur

    if recur is not None:
        # 周期计划的解析点如果已经过了（"每天早上7点半"在 9 点说），
        # parse_when 的"只有时刻"分支已经顺延到明天——但 day+hour 组合
        # 不会顺延（"每周三下午3点"在今天周三 16 点说会落今天 15:00）。
        # 周期计划落过去没有意义，按周期推到下一个未来点。
        now = _now(base, tz)
        step = 86400 if recur == "daily" else 7 * 86400
        while parsed.ts <= int(now.timestamp()):
            parsed = ParsedTime(parsed.ts + step, parsed.precision,
                                parsed.guessed, parsed.matched)
        return parsed, recur

    if parsed.ts <= int(_now(base, tz).timestamp()):
        # 非周期计划落过去：用户说漏了（"今天下午3点"在 16 点说），
        # 或在复述历史。两种都不能硬触发，反问。
        return None, recur
    return parsed, recur
