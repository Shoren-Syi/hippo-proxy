"""CLI 初始化、维护与备份命令（init / doctor / recompute / consolidate / pin / archive）。"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from pathlib import Path

from . import __version__, log
from .config import default_config_text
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



def _cli_cfg(args: argparse.Namespace):
    from . import cli as _cli
    return _cli._config_for(args)

def _cli_db(args: argparse.Namespace) -> Path:
    from . import cli as _cli
    return _cli._db_path(args)

def cmd_init(args: argparse.Namespace) -> int:
    target = Path(args.dir).expanduser() if args.dir else Path.home() / ".hippo"
    target.mkdir(parents=True, exist_ok=True)

    cfg_file = target / "config.yaml"
    if not cfg_file.exists():
        text = default_config_text().replace("~/.hippo/mem.db", str(target / "mem.db"))
        cfg_file.write_text(text, encoding="utf-8")
        print(f"  配置  {cfg_file}")
    else:
        print(f"  配置  {cfg_file} (已存在，跳过)")

    persona = target / "persona.md"
    if not persona.exists():
        persona.write_text(PERSONA_TEMPLATE, encoding="utf-8")
        print(f"  人设  {persona}")

    db = target / "mem.db"
    conn = connect(db)
    try:
        applied = mig.migrate(conn)
        ver = mig.current_version(conn)
    finally:
        conn.close()
    if applied:
        print(f"  数据库 {db}  (应用迁移 {applied} → v{ver})")
    else:
        print(f"  数据库 {db}  (已是最新 v{ver})")

    if args.force_rebuild and db.exists():
        pass
    print("\n完成。下一步：hippo serve --port 8787")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    checks: list[tuple[str, bool, str]] = []

    checks.append(("Python ≥ 3.11", sys.version_info >= (3, 11), sys.version.split()[0]))

    sv = sqlite3.sqlite_version_info
    checks.append(("SQLite ≥ 3.34", sv >= (3, 34), sqlite3.sqlite_version))

    try:
        fts = supports_trigram()
    except Exception:  # noqa: BLE001
        fts = False
    checks.append(("FTS5 trigram 可用", fts, "ok" if fts else "不可用，需重编 SQLite"))

    db = _cli_db(args)
    try:
        db.parent.mkdir(parents=True, exist_ok=True)
        conn = connect(db)
        ver = mig.current_version(conn)
        conn.close()
        checks.append(("数据库可读写", True, f"{db} v{ver}"))
    except Exception as e:  # noqa: BLE001
        checks.append(("数据库可读写", False, str(e)))

    try:
        import fastapi
        import httpx
        import uvicorn

        checks.append(("代理依赖", True,
                       f"fastapi {fastapi.__version__} / uvicorn {uvicorn.__version__} / "
                       f"httpx {httpx.__version__}"))
    except ImportError as e:  # noqa: BLE001
        checks.append(("代理依赖", False,
                       f"缺 {e.name}：pip install hippo-proxy"))

    try:
        _cli_cfg(args)
        checks.append(("配置合法", True, "ok"))
    except Exception as e:  # noqa: BLE001
        checks.append(("配置合法", False, str(e).splitlines()[0]))

    # 词表坏了不会报错，只会静默地什么都不记——那是最难查的故障
    try:
        from .core.prescreen import load_rules

        cfg = _cli_cfg(args)
        rules = load_rules(cfg.extract.lexicon_path or None)
        total = len(rules.plan) + len(rules.preference) + len(rules.fact)
        checks.append(("预筛词表", total >= 20, f"{total} 条规则 / {rules.source}"))
    except Exception as e:  # noqa: BLE001
        checks.append(("预筛词表", False, str(e).splitlines()[0]))

    # prompt 模板漏打包的话，抽取会静默退化成兜底简版：
    # 不报错、不崩，只是抽得差。这是最难查的一类故障，必须在自检里拦住。
    try:
        from .core.schema import PROMPT_TEMPLATE, load_template

        tpl = load_template()
        is_full = tpl != PROMPT_TEMPLATE
        checks.append(("抽取 prompt", is_full and "json" in tpl.lower(),
                       f"{len(tpl)} 字符" + ("" if is_full else "（用的是兜底简版！）")))
    except Exception as e:  # noqa: BLE001
        checks.append(("抽取 prompt", False, str(e).splitlines()[0]))

    width = max(len(n) for n, _, _ in checks)
    for name, ok, detail in checks:
        print(f"  {'[OK]' if ok else '[FAIL]'}  {name.ljust(width)}  {detail}")
    passed = sum(1 for _, ok, _ in checks if ok)
    print(f"\n{passed}/{len(checks)} 通过")
    return 0 if passed == len(checks) else 1


def cmd_recompute(args: argparse.Namespace) -> int:
    """每日重算权重与 tier（M14.2）。

    `--explain` 单独给一条事件拆公式：调参时最常问的是"为什么它掉下去了"，
    没有这个就得写脚本 import compute_weight。
    """
    from .core.dynamics import recompute
    from .core.weight import explain

    cfg = _cli_cfg(args)
    store = Store.open(_cli_db(args), cfg)
    try:
        if args.explain:
            ev = store.get_event(int(args.explain))
            if ev is None:
                print(f"没有 id={args.explain} 的事件")
                return 2
            d = explain(ev, None, cfg=cfg.weight)
            print(f"#{ev.id}  {ev.summary or ev.raw[:40]}")
            print(f"  w0            {d['w0']:.4f}   写入时定的，之后不再变")
            print(f"  距上次想起     {d['age_days']:.1f} 天")
            print(f"  基准半衰期     {d['base_half_life']:.0f} 天（按 w0 分档）")
            print(f"  召回 {d['recall']} 次 → 半衰期 {d['half_life']:.0f} 天")
            print(f"  衰减系数      {d['decay']:.4f}")
            print(f"  → weight      {d['weight']:.4f}   tier={d['tier']}")
            return 0

        rep = recompute(store, cfg=cfg.weight, dry_run=args.dry_run,
                        session=args.session or None, limit=args.limit)
        tag = "（试算，未写库）" if rep.dry_run else ""
        print(f"重算完成{tag}：{rep.line()}")
        print(f"  变动 {rep.changed} 条　weight {rep.w_min:.3f}/{rep.w_avg:.3f}/{rep.w_max:.3f}"
              f"（min/avg/max）")
        print(f"  迁移 {rep.matrix()}")
        if rep.pinned_bad:
            print(f"  [!] pinned 却不是 hot 的 {rep.pinned_bad} 条（应为 0）")
        return 0
    finally:
        store.close()


class _Summary:
    """把 `Encoder.chat` 包成同步回调，**复用同一个事件循环**。

    每簇各 `asyncio.run()` 会重复建 loop，上千簇时开销可观，而且
    httpx 的连接池会跟着重建——巩固是夜间批量跑，白白多付 TLS 握手。
    """

    def __init__(self, cfg: Any, key: str):
        import asyncio
        import httpx

        self.cfg = cfg
        self.loop = asyncio.new_event_loop()
        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=10.0, read=cfg.extract.timeout,
                                  write=30.0, pool=10.0),
        )
        from .core.encode import Encoder
        self.encoder = Encoder(cfg, self.client, key)

    def __call__(self, messages: list[dict[str, str]]):
        return self.loop.run_until_complete(self.encoder.chat(messages))

    def close(self) -> None:
        try:
            self.loop.run_until_complete(self.client.aclose())
        finally:
            self.loop.close()


def cmd_consolidate(args: argparse.Namespace) -> int:
    """夜间巩固（M15）：合并重复、归档冷记忆。

    `--no-summary` 不是"降级"，是**默认行为的另一条正常路径**：
    关键词并集已经保证检索不丢，重生成摘要只是让它更好读。
    没有 API Key 时自动走这条路，不打一个"fmt 警告"然后失败。
    """
    from .core.consolidate import dup_rate, run

    cfg = _cli_cfg(args)
    store = Store.open(_cli_db(args), cfg)
    summ = None
    try:
        sessions = ([args.session] if args.session else store.event_sessions())
        if not sessions:
            print("库里还没有会话")
            return 0

        key = "" if args.no_summary else cfg.resolve_api_key(None)
        if key:
            summ = _Summary(cfg, key)
        elif not args.no_summary:
            print("（没有 API Key，只做结构合并，不重生成摘要）")

        total_merged = 0
        for s in sessions:
            before = dup_rate(store, s)
            rep = run(store, s, dry_run=args.dry_run, summarizer=summ,
                      pricing=cfg.pricing.model_dump())
            after = dup_rate(store, s)
            tag = "（试算，未写库）" if args.dry_run else ""
            print(f"[{s}]{tag} {rep.line()}")
            print(f"    可合并比例 {before:.1%} → {after:.1%}"
                  f"　摘要 {rep.summary_ok} 成 / {rep.summary_fail} 败"
                  f"　花费 ¥{rep.cost:.4f}")
            total_merged += rep.merged

        st = store.consolidation_stats()
        if st["batches"]:
            print(f"\n累计：{st['batches']} 批，合并 {st['merged']} 条"
                  f"（强 {st['strong']} / 弱 {st['weak']}）"
                  + (f"，已撤销 {st['undone']} 条" if st["undone"] else ""))
        return 0
    finally:
        if summ is not None:
            summ.close()
        store.close()


def cmd_unmerge(args: argparse.Namespace) -> int:
    """撤销一次合并。弱判据合并专用（strong=0 的那批）。

    强判据合并也允许撤销——拒绝它没有理由，只是正常不该用到。
    真正该拒绝的是"撤销一条没被合并过的记录"，那说明用户搞错了 id。
    """
    cfg = _cli_cfg(args)
    store = Store.open(_cli_db(args), cfg)
    try:
        freed = store.unmerge(int(args.id))
        if not freed:
            print(f"#{args.id} 上没有可撤销的合并（可能 id 不对，或已经撤过）")
            return 2
        print(f"已放回 {len(freed)} 条：{freed}")
        print("注意：摘要与关键词不回滚——并集是无损的，摘要是后续可能已被改写。")
        return 0
    finally:
        store.close()


def cmd_pin(args: argparse.Namespace) -> int:
    """钉住一条记忆：永不衰减、永远进 C 段。

    为什么要有手动入口：自动识别只认祈使句（"记住…"），而用户的真实意图
    经常藏在别处——"这件事你千万别忘了"命中，"我刚才说的都挺重要的"
    不命中。手动的 `--event` 是兜底，也是自动识别误判时的修正手段。

    `--off` 不把 tier 改回 warm，交给下一次 recompute：手改等于替公式做决定，
    而且改错方向（该冷的不冷）比不改更糟。
    """
    from .core.drill import format_event
    from .core.turns import estimate_tokens

    store = Store.open(_cli_db(args), _cli_cfg(args))
    try:
        if args.event:
            if store.get_event(args.event) is None:
                print(f"没有找到事件 {args.event}")
                return 1
            store.set_pinned(args.event, not args.off)
            e = store.get_event(args.event)
            state = "已撤销钉住" if args.off else "已钉住"
            print(f"{state} #{args.event}：{e.raw[:40] if e else ''}")
            if not args.off and e is not None:
                print("它现在会以 hot 档注入（关键词 + 摘要 + 原文）。")
            return 0

        items = store.list_pinned(args.session)
        if not items:
            print("还没有钉住任何记忆。用 `hippo pin --event N` 钉一条。")
            return 0
        print(f"钉住 {len(items)} 条（永不衰减，每轮都进 C 段）：")
        for e in items:
            print(f"  #{e.id:<4} {e.raw[:50]}")
        used = sum(estimate_tokens(format_event(e)) for e in items)
        print(f"\n合计约 {used} token（C 段预算 200）"
              f"，超了会被裁。清理用 `hippo pin --event N --off`。")
        return 0
    finally:
        store.close()


def cmd_curiosity(args: argparse.Namespace) -> int:
    """好奇队列：它想问什么、今天问过几次、问完有没有人接。

    `--list` 走的是**和线上完全同一条** build_queue：CLI 里另写一套
    "仅供参考"的排序，看的时候是一个样，跑起来是另一个样。
    """
    from .core.curiosity import Curiosity, build_queue, format_queue, format_stats

    cfg = _cli_cfg(args)
    store = Store.open(_cli_db(args), cfg)
    try:
        sessions = ([args.session] if args.session
                    else store.list_sessions() or ["main"])

        if args.list:
            for s in sessions:
                q = build_queue(store, s, cfg=cfg,
                                limit=getattr(cfg.curiosity, "queue_size", 5))
                print(f"=== {s} ===")
                print(format_queue(q))
            return 0

        if args.tick:
            from .core.curiosity import Curiosity as _C
            eng = _C(store, cfg)
            n = eng.tick()
            print(f"准备 {n} 条（入队不算发言，额度在说出口时才扣）")
            return 0

        eng = Curiosity(store, cfg)
        for s in sessions:
            st = eng.stats(s)
            print(f"=== {s} ===")
            print(format_stats(st, store.curiosity_rows(
                s, limit=5, since=eng.quota.day_bounds()[0])))
        return 0
    finally:
        store.close()


def cmd_archive(args: argparse.Namespace) -> int:
    """归档冷记忆（M15.3）。**物理搬走，不是复制一份再标记**。

    为什么要搬：手册要求"主库体积降 ≥20%"。复制 + `archived=1` 的话，
    `raw` 还在主库，一个字节都不会少，而 raw 正是体积的大头。
    """
    from datetime import datetime as _dt

    cfg = _cli_cfg(args)
    db = _cli_db(args)
    store = Store.open(db, cfg)
    try:
        adir = (Path(args.archive_dir).expanduser() if args.archive_dir
                else db.parent / "archive")
        now = int(_dt.now().timestamp())
        ids = store.archive_candidates(
            max_weight=args.max_weight, idle_days=args.idle_days,
            now=now, limit=args.limit)
        if not ids:
            print(f"没有够格归档的事件（条件：cold · weight<{args.max_weight}"
                  f" · {args.idle_days} 天没被想起）")
            return 0
        before = store.db_bytes(live=False)
        if args.dry_run:
            print(f"[试算] 够格 {len(ids)} 条，预计主库 "
                  f"{before / 1024:.0f}KB → 约 {before * 0.5 / 1024:.0f}KB")
            return 0

        target = adir / f"mem-{_dt.now().year}.db"
        r = store.archive_to(ids, target, now=now, vacuum=not args.no_vacuum)
        drop = (1 - r["file_size"] / before) if before else 0.0
        print(f"归档 {r['moved']} 条 → {target}")
        print(f"  主库 {before / 1024:.0f}KB → {r['file_size'] / 1024:.0f}KB"
              f"（降 {drop:.0%}）"
              + ("　[跳过 VACUUM，文件未收缩]" if args.no_vacuum else ""))
        print("  还原：hippo restore --id <事件id>"
              + (f" --archive-dir {adir}" if args.archive_dir else ""))
        return 0
    finally:
        store.close()


def cmd_backup(args: argparse.Namespace) -> int:
    """生成一份一致快照到 <库目录>/backups/，保留最近 keep 份（M28.3）。"""
    db = _cli_db(args)
    bdir = Path(args.backups_dir).expanduser() if args.backups_dir else None
    try:
        target = backup_mod.backup(db, keep=args.keep, backups_dir=bdir)
    except FileNotFoundError as exc:
        print(f"{exc}\n先运行：hippo init", file=sys.stderr)
        return 1
    files = backup_mod.list_backups(target.parent)
    size = target.stat().st_size
    print(f"备份完成 → {target}")
    print(f"  {size / 1024:.0f}KB　现有备份 {len(files)} 份"
          f"（保留最近 {args.keep} 份）")
    return 0
