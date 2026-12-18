"""DAO 层：全项目唯一允许出现 SQL 的业务模块（迁移执行器除外）。

约定：
  - 所有语句参数化，禁止字符串拼接值。
  - 对外只返回 models 里的 Pydantic 对象。
  - 需要多语句原子性的方法，内部用 transaction()；单语句不用，省一次 BEGIN。
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

from ..log import get_logger
from .keywords import clean_values as _clean_values_import
from .db import connect, table_exists, transaction
from .facts import KeyTable, decide_fact, load_keys
from .keywords import STOPWORDS, clean_keywords
from .schema import anchor_raw
from .models import (
    Affect, CardTrait, Curiosity, Doubt, Entity, Event, Fact, LedgerEntry, Metric,
    Plan, Turn,
)

log = get_logger("store")

# 倒排聚合阶段的超量系数（M10.1）。聚合时还不知道 session / 是否被取代，
# 只能先多取一点，过滤完再截。4 是实测的折中：
# 单 session 库上它是纯浪费（取 4 倍还只用前 1 倍），多 session 库上它是补偿。
# 调大到 20 会让聚合阶段白扫 3 倍的行；调到 1 会在 15 窗口的库上丢结果。
KW_OVERFETCH = 4


def _one_edit(a: str, b: str) -> bool:
    """两个词的编辑距离是否 ≤1（替换 / 插入 / 删除 一个字符）。

    不用 DP 矩阵：长度差和"一处不同"这两条判据就够，而且快 20 倍——
    这段代码在查询路径上会被调用几百次。
    """
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        diff = 0
        for x, y in zip(a, b):
            if x != y:
                diff += 1
                if diff > 1:
                    return False
        return True
    if la > lb:
        a, b = b, a
        la, lb = lb, la
    i = 0
    while i < la and a[i] == b[i]:
        i += 1
    return a[i:] == b[i + 1:]


class StoreError(RuntimeError):
    pass


class NoEvidenceError(StoreError):
    """角色卡特征必须挂证据（手册 M7.2）。"""


@dataclass
class FactWrite:
    """一次事实写入的结果。

    `action` 不是"成功/失败"两态，而是六种：reject / doubt / same / refine /
    replace / insert。写报告和日志时要分开统计——把 refine 算进 replace，
    "用户搬了几次家"就会虚高，而那正是这个模块要回答的问题。
    """

    id: int | None
    action: str
    decision: Any  # facts.Decision，这里用 Any 是为了不把 dataclass 类型拧成循环导入

    @property
    def written(self) -> bool:
        return self.action in ("insert", "refine", "replace", "same")


# 批量导入时临时摘除的 FTS 触发器（与 001_init.sql 保持一致）
_FTS_TRIGGERS = ("events_ai", "events_ad", "events_au")

_KEYS: KeyTable | None = None


def fact_keys() -> KeyTable:
    """事实词表。惰性加载：导入模块时读文件会让 `import hippo.store` 有 IO 副作用。"""
    global _KEYS
    if _KEYS is None:
        _KEYS = load_keys()
    return _KEYS

_CREATE_FTS_TRIGGERS = (
    """
    CREATE TRIGGER events_ai AFTER INSERT ON events BEGIN
        INSERT INTO events_fts(rowid, summary, keywords)
        VALUES (new.id, new.summary, new.keywords);
    END
    """,
    """
    CREATE TRIGGER events_ad AFTER DELETE ON events BEGIN
        INSERT INTO events_fts(events_fts, rowid, summary, keywords)
        VALUES ('delete', old.id, old.summary, old.keywords);
    END
    """,
    """
    CREATE TRIGGER events_au AFTER UPDATE OF summary, keywords ON events BEGIN
        INSERT INTO events_fts(events_fts, rowid, summary, keywords)
        VALUES ('delete', old.id, old.summary, old.keywords);
        INSERT INTO events_fts(rowid, summary, keywords)
        VALUES (new.id, new.summary, new.keywords);
    END
    """,
)

_BULK_EVENT_SQL = (
    "INSERT INTO events(id, session, event_time, ingest_time, tier, weight, w0,"
    " keywords, summary, raw) VALUES (?,?,?,?,?,?,?,?,?,?)"
)


def _now() -> int:
    return int(time.time())


def _split_tokens(keywords: str | Sequence[str]) -> list[str]:
    """切分并清洗关键词。清洗策略在 keywords.py，这里只是调用点。

    放在写入层而不是调用方，是为了让"脏关键词进不来"成为结构性保证：
    以后无论谁调 add_event，都不需要记得先清洗。
    """
    return clean_keywords(keywords)


def _dedupe_tokens(keywords: str | Sequence[str]) -> list[str]:
    """只做机械去重，不做策略清洗。

    调用方已经用实体名上下文清洗过一遍时走这条（见 add_event 的 precleaned）：
    再洗一次会把"猫"这种单字实体名当成长度不合规砍掉，
    而实体名恰恰是最该保留的关键词。
    """
    if isinstance(keywords, str):
        raw = keywords.replace("，", " ").replace(",", " ").split()
    else:
        raw = list(keywords)
    seen, out = set(), []
    for t in raw:
        t = str(t).strip()
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out


class StoreBaseMixin:
    def __init__(self, conn: sqlite3.Connection, cfg: Any = None):
        self.conn = conn
        # 配置挂在 store 上，而不是让检索层自己去 load_config：
        # 一次检索要读 4 个 section（retrieve/rank/pack/decay），
        # 每个都去解析一遍 yaml 是 4 次文件 IO，而这条路径每轮对话都走。
        #
        # `cfg=None` 时检索层用代码里的默认值（不是"没有配置"，是"用同一套默认"）。
        # 测试基本都走这条：它们要的是行为，不是配置。
        #
        # explore_mode（M25.3）：好奇探索期间为 True，所有写操作在 tx()
        # 里被拒。放在 store 上而不是当参数往下传——写路径有 38 个方法，
        # 靠"记得传参"是守不住的。
        self.explore_mode = False
        if cfg is not None:
            self.attach_config(cfg)

    def attach_config(self, cfg: Any) -> None:
        self.cfg = cfg
        for name in ("retrieve", "rank", "pack", "decay"):
            section = getattr(cfg, name, None)
            if section is not None:
                setattr(self, f"{name}_cfg", section)

    # ------------------------------------------------------------------ 生命周期
    @classmethod
    def open(cls, path: str | Path, cfg: Any = None) -> "Store":
        """打开库，并**顺手把 schema 升到最新**。

        为什么 open 要迁移：用户 `pip install -U` 之后不会记得敲 `hippo migrate`。
        实测代价是这样的——老库（v3）缺 `cached_tokens` 列，`run_stats()`
        抛 `no such column`，而 `hippo stats` 里那句 `except Exception: pass`
        把它吞了，于是报表少了一整段，看起来"这个库没有抽取记录"。

        **升级完包之后功能静默变少**，是比崩溃更难查的一类故障。
        迁移本身幂等（已是最新就返回空列表），一次 SELECT 的开销可以忽略。

        显式的 `hippo migrate` 仍然保留：它会把每一步打印出来，
        排查迁移失败时要用。
        """
        from .migrate import migrate

        conn = connect(path)
        try:
            applied = migrate(conn)
            if applied:
                log.info("schema.auto_migrated", extra={"fields": {
                    "path": str(path), "applied": applied}})
        except Exception:  # noqa: BLE001
            # 迁移失败就把连接还回去，让调用方看到真实错误，
            # 而不是拿着一个半新半旧的库继续跑。
            conn.close()
            raise
        return cls(conn, cfg)

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """可重入事务。

        M5.3 要把 entities→events→traits→facts→plans→doubts 写成一个原子块，
        而每个写方法内部自己也要事务。直接嵌套会 `cannot start a transaction
        within a transaction`。

        两条路：把每个方法拆成"带事务/不带事务"两份（方法数翻倍），
        或者让事务可重入（十行）。选后者。

        判据是 conn.in_transaction：isolation_level=None 时单条语句自动提交，
        语句结束后它必然是 False，所以外层没开事务时这里照常 BEGIN。
        """
        # 守卫放在最前面，连着 in_transaction 分支一起拦：不然"已经在事务里"
        # 就成了绕过只读限制的后门。
        self._assert_writable()
        if self.conn.in_transaction:
            yield self.conn
        else:
            with transaction(self.conn) as c:
                yield c

    def _assert_writable(self) -> None:
        """只读模式（M25.3）下写库一律拒绝。

        三个不走 tx() 的写方法（mark_doubt_asked / bump_doubt_impact /
        set_state）必须自己调它——它们是单语句自动提交，没有闸门。
        这条守卫有没有漏，test_m25_3 会拿一张方法清单逐个试。
        """
        if self.explore_mode:
            raise PermissionError("explore_mode：好奇探索只读，不许写库（M25.3）")

