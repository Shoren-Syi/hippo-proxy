"""命令行入口：init / doctor / stats / remember / recall / serve。"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from typing import Any
from pathlib import Path

from . import __version__, log
from .config import default_config_text, load_config
from .core import backup as backup_mod
from .core import migrate as mig
from .core.db import connect, supports_trigram
from .core.store import Store

PERSONA_TEMPLATE = """# 我是谁

（在这里写 AI 的人设。这段会**每轮**都进上下文，请控制在 500 token 以内。）

## 行为准则

- 不确定的事，问一次就好，问完不再纠结。
- 不知道就说不知道。人也会忘事，这不是缺陷。
- 做不到的事可以直说，不要硬编。
"""


# ---------------------------------------------------------------- 工具函数
def _config_for(args: argparse.Namespace):
    """--dir 指定的目录里如果有 config.yaml，就用它。

    不这么做的话 `hippo init --dir /tmp/x` 建好的配置，
    `hippo serve --dir /tmp/x` 会视而不见，去读 ~/.hippo/config.yaml ——
    用户改了半天配置不生效，还找不到原因。
    """
    explicit = getattr(args, "config", None)
    if explicit:
        return load_config(explicit)
    d = getattr(args, "dir", None)
    if d:
        candidate = Path(d).expanduser() / "config.yaml"
        if candidate.exists():
            return load_config(candidate)
    return load_config()


def _db_path(args: argparse.Namespace) -> Path:
    if getattr(args, "dir", None):
        return Path(args.dir).expanduser() / "mem.db"
    try:
        return _config_for(args).db_file
    except Exception:
        return Path.home() / ".hippo" / "mem.db"


from .cli_ops import (
    PERSONA_TEMPLATE, _Summary, cmd_archive, cmd_backup, cmd_consolidate,
    cmd_curiosity, cmd_doctor, cmd_init, cmd_pin, cmd_recompute, cmd_unmerge,
)
from .cli_query import (
    _print_disk, cmd_budget, cmd_facts, cmd_merge, cmd_recall,
    cmd_remember, cmd_restore, cmd_stats, cmd_traits, cmd_why,
)

def cmd_extract(args: argparse.Namespace) -> int:
    """手动跑一次抽取。

    为什么必须有这个命令：
      1. 代理里的抽取是"攒够 5 轮才抽"，聊 3 轮就关掉的那 3 轮会留在 pending。
         `hippo extract --force` 是手动补的唯一入口（M21 会做成自动心跳）。
      2. 调 prompt 时，你需要"只抽这一个窗口、只花这一次钱"的能力，
         而不是去跟代理聊天。
      3. `--dry-run` 能在不花钱的前提下看清"到底有多少东西等着抽"。
    """
    import asyncio

    cfg = _config_for(args)
    db = _db_path(args)
    if not db.exists():
        print(f"数据库不存在：{db}", file=sys.stderr)
        return 1

    sessions = [args.session] if args.session else _all_sessions(db)
    if not sessions:
        print("库里没有任何对话。先聊两句，或 hippo remember 一条。")
        return 0

    store = Store.open(db)
    try:
        if args.dry_run:
            total = 0
            for s in sessions:
                n = store.pending_turn_count(s)
                total += n
                print(f"  {s:<24} {n:>4} 条未抽取 turn")
            print(f"\n合计 {total} 条。加 --force 立刻抽，不加则等攒够 "
                  f"{cfg.extract.every_n_turns} 轮。")
            return 0

        key = cfg.resolve_api_key(None)
        if not key:
            print("缺少 API Key：设 DEEPSEEK_API_KEY 或写进 config.deepseek.api_key",
                  file=sys.stderr)
            return 1

        rep_all = asyncio.run(_extract_sessions(cfg, store, key, sessions, args.force))
    finally:
        store.close()

    for rep in rep_all:
        print(f"\n[{rep.session}]")
        for r in rep.results:
            print("  " + r.line())
        if rep.results:
            print(f"  小计：事件 {rep.events} 条，花费 ¥{rep.cost:.4f}")
    return 0


def _all_sessions(db: Path) -> list[str]:
    with Store.open(db) as store:
        return store.list_sessions()


async def _extract_sessions(cfg, store, key: str, sessions: list[str], force: bool):
    import httpx

    from .core.encode import Encoder
    from .core.extractor import Extractor

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(connect=10.0, read=cfg.extract.timeout,
                              write=30.0, pool=10.0),
    ) as client:
        ex = Extractor(store, cfg, Encoder(cfg, client, key))
        out = []
        for s in sessions:
            out.append(await ex.run(s, force=force))
        return out


def cmd_serve(args: argparse.Namespace) -> int:
    """起代理。这一步之后，客户端只需要改 base_url。"""
    import uvicorn

    from .adapters.proxy import create_app

    cfg = _config_for(args)
    if args.dir:
        cfg.db_path = str(Path(args.dir).expanduser() / "mem.db")
    port = args.port

    db = Path(cfg.db_path).expanduser()
    if not db.exists():
        print(f"数据库不存在：{db}\n先运行：hippo init{' --dir ' + args.dir if args.dir else ''}",
              file=sys.stderr)
        return 1

    base = f"http://{args.host}:{port}"
    log.setup(log_dir=db.parent / "logs")
    try:
        made = backup_mod.ensure_daily(db)
        if made:
            print(f"  备份      {made}（今日首份，自动）")
    except Exception as exc:  # noqa: BLE001
        # 备份失败不该拦住对话服务：记忆是锦上添花，不是路由器。
        print(f"  备份      今日自动备份失败：{exc}", file=sys.stderr)
    print(f"hippo-proxy proxy ready → {base}")
    print(f"  OpenAI API   {base}/v1")
    print(f"  Visual Board {base}/board")
    print(f"  Database     {db}")
    print(f"  Logs         {log.current_log_file(db.parent / 'logs')}")
    print(f"  Upstream     {cfg.deepseek.base_url}")
    print(f"  Session      Header {cfg.session.header}: <name> (auto-grouped by first message if omitted)")
    print()
    print("Quickstart: point any OpenAI-compatible client (OpenAI SDK / SillyTavern / Ollama / etc.)")
    print(f"  base_url = \"{base}/v1\"")
    print()
    # 输出被重定向到文件/管道时 Python 默认块缓冲，uvicorn 一启动就再也不
    # 刷缓冲 —— 用户在日志里根本看不到这段引导。显式 flush。
    sys.stdout.flush()

    uvicorn.run(create_app(cfg), host=args.host, port=port,
                log_level=args.log_level, access_log=False)
    return 0


# ---------------------------------------------------------------- 入口
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="hippo",
        description="hippo-proxy · Zero-Vector-DB SQLite Memory Proxy & Visual Graph for OpenAI-compatible LLMs",
    )
    p.add_argument("--version", action="version", version=f"hippo-proxy {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--dir", help="工作目录（默认 ~/.hippo）")
        sp.add_argument("--config", help="配置文件路径")

    pi = sub.add_parser("init", help="初始化配置、人设与数据库")
    common(pi)
    pi.add_argument("--force-rebuild", action="store_true", help="忽略已有数据（危险）")
    pi.set_defaults(func=cmd_init)

    pd = sub.add_parser("doctor", help="环境自检")
    common(pd)
    pd.set_defaults(func=cmd_doctor)

    pg = sub.add_parser("recompute", help="重算权重与分层（M14）")
    common(pg)
    pg.add_argument("--dry-run", action="store_true", help="只算不写")
    pg.add_argument("--session", default="", help="只重算这个会话")
    pg.add_argument("--limit", type=int, default=0)
    pg.add_argument("--explain", type=int, default=0, metavar="ID",
                    help="拆开一条事件的权重公式")
    pg.set_defaults(func=cmd_recompute)

    pc = sub.add_parser("consolidate", help="夜间巩固：合并重复 + 归档（M15）")
    common(pc)
    pc.add_argument("--session", default="", help="只处理这个会话")
    pc.add_argument("--dry-run", action="store_true", help="只算不写")
    pc.add_argument("--no-summary", action="store_true",
                    help="不重生成摘要，只做结构合并")
    pc.set_defaults(func=cmd_consolidate)

    pu = sub.add_parser("unmerge", help="撤销一次合并（M15.2）")
    common(pu)
    pu.add_argument("--id", type=int, required=True, help="主记录 id")
    pu.set_defaults(func=cmd_unmerge)

    pp = sub.add_parser("pin", help="钉住 / 撤销钉住（M16.2）")
    common(pp)
    pp.add_argument("--event", type=int, default=0, help="事件 id")
    pp.add_argument("--off", action="store_true", help="撤销钉住")
    pp.add_argument("--list", action="store_true", help="列出已钉住的")
    pp.add_argument("--session", default="main")
    pp.set_defaults(func=cmd_pin)

    pc = sub.add_parser("curiosity", help="好奇队列：看它想问什么（M25）")
    common(pc)
    pc.add_argument("--list", action="store_true", help="列出当前队列")
    pc.add_argument("--tick", action="store_true", help="手动跑一轮准备（调试用）")
    pc.add_argument("--session", default="", help="只看某个会话")
    pc.set_defaults(func=cmd_curiosity)

    pa = sub.add_parser("archive", help="归档冷记忆（M15.3）")
    common(pa)
    pa.add_argument("--dry-run", action="store_true", help="只算不搬")
    pa.add_argument("--max-weight", type=float, default=0.05)
    pa.add_argument("--idle-days", type=int, default=365)
    pa.add_argument("--limit", type=int, default=0)
    pa.add_argument("--archive-dir", default="", help="归档库目录（默认 <db>/archive）")
    pa.add_argument("--no-vacuum", action="store_true",
                    help="不 VACUUM（文件不会缩小，但省几秒）")
    pa.set_defaults(func=cmd_archive)

    pr2 = sub.add_parser("restore", help="恢复：整库从备份，或从归档库拉单条")
    common(pr2)
    grp = pr2.add_mutually_exclusive_group()
    grp.add_argument("--id", type=int, help="事件 id（从归档库拉回，M15.3）")
    grp.add_argument("--latest", action="store_true",
                     help="用最近一份整库备份恢复（先停服务）")
    grp.add_argument("--backup", default="",
                     help="用指定备份文件恢复整库")
    pr2.add_argument("--archive-dir", default="")
    pr2.add_argument("--backups-dir", default="")
    pr2.set_defaults(func=cmd_restore)

    pbu = sub.add_parser("backup", help="备份数据库（VACUUM INTO，保留最近 7 份）")
    common(pbu)
    pbu.add_argument("--keep", type=int, default=backup_mod.DEFAULT_KEEP,
                     help="保留最近几份（默认 7）")
    pbu.add_argument("--backups-dir", default="",
                     help="备份目录（默认 <库目录>/backups）")
    pbu.set_defaults(func=cmd_backup)

    ps = sub.add_parser("stats", help="统计")
    common(ps)
    ps.add_argument("--disk", action="store_true",
                    help="磁盘占用明细（活数据/空闲页/归档库）")
    ps.add_argument("--giveup", action="store_true",
                    help="能力边界：按 level/原因 聚合弃权记录（M22.3）")
    ps.add_argument("--ledger", action="store_true",
                    help="奖励账簿：待结算/已结算/RPE/懊悔记忆（M23）")
    ps.add_argument("--session", help="只统计某个会话（配合 --giveup / --ledger）")
    ps.add_argument("--heartbeat", action="store_true",
                    help="心跳状态：最近一次 tick / 今日升级调用数（M24）")
    ps.add_argument("--budget", action="store_true",
                    help="日预算明细：已用 / 限额 / 是否降级（M27.3）")
    ps.set_defaults(func=cmd_stats)

    pb = sub.add_parser("budget", help="日预算：看状态 / 手动恢复（M27.3）")
    common(pb)
    pb.add_argument("action", nargs="?", default="status",
                    choices=["status", "reset"], help="默认 status")
    pb.set_defaults(func=cmd_budget)

    pr = sub.add_parser("remember", help="手动写入一条记忆")
    common(pr)
    pr.add_argument("text", nargs="+")
    pr.add_argument("--summary")
    pr.add_argument("--keywords", help="逗号分隔")
    pr.add_argument("--session", default="main")
    pr.add_argument("--kind", default="event")
    pr.add_argument("--pin", action="store_true")
    pr.set_defaults(func=cmd_remember)

    pc = sub.add_parser("recall", help="调试检索")
    common(pc)
    pc.add_argument("query", nargs="+")
    pc.add_argument("--session", default="main")
    pc.add_argument("--limit", type=int, default=10)
    pc.add_argument("--l1", action="store_true", help="只跑分类层（谁/何时/要历史）")
    pc.add_argument("--explain", action="store_true", help="解释这句话被读成了什么")
    pc.add_argument("--raw", action="store_true", help="连原文层一起跑，打印注入文本")
    pc.add_argument("--deep", action="store_true",
                    help="额外查归档库（一年前的冷记忆，不进正常检索）")
    pc.set_defaults(func=cmd_recall)

    pw = sub.add_parser("why", help="看一句话为什么被预筛放行/挡掉")
    common(pw)
    pw.add_argument("text", nargs="+")
    pw.add_argument("--session", default="main")
    pw.add_argument("--prev", default="", help="上一轮 AI 的回复，用于 answer_to_question")
    pw.set_defaults(func=cmd_why)

    pe = sub.add_parser("extract", help="手动跑一次抽取（补尾巴 / 调 prompt）")
    common(pe)
    pe.add_argument("--session", help="只处理这个会话；不传则处理全部")
    pe.add_argument("--force", action="store_true",
                    help="不足 every_n_turns 也抽（补聊到一半的尾巴）")
    pe.add_argument("--dry-run", action="store_true", help="只看有多少待抽，不调模型")
    pe.set_defaults(func=cmd_extract)

    pt = sub.add_parser("traits", help="看角色卡 / 列出实体")
    common(pt)
    pt.add_argument("--entity", help="实体名（可以是别名）")
    pt.add_argument("--session", default="main")
    pt.set_defaults(func=cmd_traits)

    pf = sub.add_parser("facts", help="看当前事实 / 某个时间点的事实")
    common(pf)
    pf.add_argument("key", nargs="?", help="事实名（city / employer …）")
    pf.add_argument("--at", help="时间点，如 2026-03-01 或 去年冬天")
    pf.add_argument("--session", default="main")
    pf.set_defaults(func=cmd_facts)

    pm = sub.add_parser("merge", help="把两个实体并成一个（不可逆）")
    common(pm)
    pm.add_argument("src", type=int, help="被并掉的实体 id")
    pm.add_argument("dst", type=int, help="保留的实体 id")
    pm.set_defaults(func=cmd_merge)

    pv = sub.add_parser("serve", help="启动代理与可视化看板（改一行 base_url 就能用）")
    common(pv)
    pv.add_argument("--host", default="127.0.0.1")
    pv.add_argument("--port", type=int, default=8787)
    pv.add_argument("--log-level", default="info")
    pv.set_defaults(func=cmd_serve)

    pmcp = sub.add_parser("mcp", help="Run stdio MCP server (for Claude Code / Cursor / Codex / Claude Desktop)")
    common(pmcp)
    pmcp.add_argument("--session", default="main", help="Default session namespace (default: main)")
    pmcp.set_defaults(func=cmd_mcp)
    return p


def cmd_mcp(args: argparse.Namespace) -> int:
    """Start the zero-dependency MCP stdio server."""
    from .adapters.mcp import run_mcp

    cfg = _config_for(args)
    db = _db_path(args)
    return run_mcp(db, cfg, session=args.session)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
