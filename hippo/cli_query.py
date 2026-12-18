"""CLI 统计、记忆读写、事实与实体查询命令。"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from . import log
from .core import backup as backup_mod
from .core.store import Store

def _cli_cfg(args: argparse.Namespace):
    from . import cli as _cli
    return _cli._config_for(args)

def _cli_db(args: argparse.Namespace) -> Path:
    from . import cli as _cli
    return _cli._db_path(args)

def cmd_restore(args: argparse.Namespace) -> int:
    """恢复整库（--latest / --backup）或从归档库拉回单条（--id，原 id 不变）。"""
    db = _cli_db(args)

    if args.latest or args.backup:
        if args.id:
            print("--id 与 --latest/--backup 互斥：前者拉单条事件，"
                  "后者还原整个数据库。", file=sys.stderr)
            return 2
        bdir = (Path(args.backups_dir).expanduser() if args.backups_dir
                else backup_mod.backups_dir_for(db))
        src = Path(args.backup).expanduser() if args.backup else backup_mod.latest_backup(bdir)
        if src is None:
            print(f"没有找到任何备份（找过 {bdir}）。先运行：hippo backup",
                  file=sys.stderr)
            return 2
        try:
            backup_mod.restore(db, src)
        except FileNotFoundError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        print(f"已从备份恢复 → {db}")
        print(f"  来源 {src}")
        print(f"  旧库改名 {db.name}.pre-restore-*.bak 留作后悔药")
        print("  下一步：hippo doctor")
        return 0

    if not args.id:
        print("需要 --id（归档库拉单条）或 --latest / --backup（还原整库）。",
              file=sys.stderr)
        return 2

    cfg = _cli_cfg(args)
    store = Store.open(db, cfg)
    try:
        adir = (Path(args.archive_dir).expanduser() if args.archive_dir
                else db.parent / "archive")
        got = store.restore_from([args.id], adir)
        if not got:
            print(f"归档库里没有 #{args.id}（找过 {adir}）")
            return 2
        ev = store.get_event(got[0])
        print(f"已恢复 #{got[0]}：{(ev.raw if ev else '')[:40]}")
        return 0
    finally:
        store.close()


def cmd_stats(args: argparse.Namespace) -> int:
    store = Store.open(_cli_db(args), _cli_cfg(args))
    cfg_stats = _cli_cfg(args)
    try:
        # 降级是"看起来正常、其实在省电"的状态，必须主动报出来。
        # 只在超限时打一行，不超限不占版面；`--budget` 看详情。
        try:
            from .core.budget import check as budget_check
            st = budget_check(store, cfg_stats)
            if st.degraded:
                print(f"预算降级中：今日 {st.used:,} / {st.limit:,} token"
                      f"（{st.pct:.0f}%），停止抽取、记忆暂停。"
                      f"次日 00:00 自动恢复，或 `hippo budget reset`。\n")
            if getattr(args, "budget", False):
                from .core.budget import format_status
                print("预算")
                for line in format_status(st).splitlines():
                    print(f"  {line}")
                print()
        except Exception as exc:  # noqa: BLE001
            print(f"预算状态读取失败：{exc}")
        counts = store.counts()
        print("表行数")
        for k, v in counts.items():
            print(f"  {k:<12} {v:>8}")
        dist = store.tier_distribution()
        if dist:
            total = sum(dist.values())
            print("\n分层分布")
            for tier in (1, 2, 3):
                n = dist.get(tier, 0)
                pct = n / total * 100 if total else 0
                label = {1: "hot", 2: "warm", 3: "cold"}[tier]
                print(f"  {label:<6} {n:>8}  {pct:5.1f}%")
        try:
            runs = store.run_stats()
            if runs.get("total"):
                print("\n抽取")
                print(f"  窗口      {runs['total']}")
                print(f"  成功率    {runs['success_rate'] * 100:.1f}%"
                      f"  (ok {runs.get('ok', 0)} / degraded {runs.get('degraded', 0)}"
                      f" / skipped {runs.get('skipped', 0)})")
                print(f"  原文丢弃  {runs['verbatim_fail']} 条（raw 锚不上）")
                print(f"  缓存命中  {runs.get('cache_hit_rate', 0) * 100:.1f}%"
                      f"  ({runs.get('cached_tokens', 0)}/{runs.get('prompt_tokens', 0)} token)")
                print(f"  累计花费  ¥{runs['cost']:.4f}")

            # 摘要质量标记：截断和"修不好"分开报，因为它们指向不同的下一步
            flags = store.summary_flag_totals()
            if flags["n"]:
                print(f"\n摘要  {flags['n']} 条")
                print(f"  被截断    {flags['truncated']} 条（内容丢了半句）")
                print(f"  已知不合格 {flags['flagged']} 条（长度/实体/人称没过，重写一次仍不行）")
        except Exception as exc:  # noqa: BLE001
            # ★ 不能静默 pass。之前这里吞掉了 "no such column: cached_tokens"，
            #   表现是"抽取这一段凭空消失"，看着像"这个库没抽过"，
            #   而其实是有 3 条记录的。报表少一段，比报表报错危险得多。
            print(f"\n抽取统计读取失败：{exc}")
            print("  提示：库可能是旧版本，运行 `hippo migrate` 后再试")

        db = _cli_db(args)
        if db.exists():
            print(f"\n库文件 {db}  {db.stat().st_size / 1024:.0f} KB")
        if getattr(args, "giveup", False):
            from .core.giveup import format_stats
            rows = store.giveup_stats(
                session=getattr(args, "session", None) or None)
            print("\n能力边界（弃权记录）")
            for line in format_stats(rows).splitlines():
                print(f"  {line}")
        if getattr(args, "heartbeat", False):
            print("\n心跳")
            raw = store.get_state("_sys", "hb:last_tick", "0")
            try:
                last = int(raw)
            except ValueError:
                last = 0
            if last:
                age = max(0, int(time.time()) - last)
                print(f"  最近一次   {time.strftime('%H:%M:%S', time.localtime(last))}"
                      f"（{age} 秒前）")
            else:
                print("  最近一次   从未（服务没起来过，或库是新的）")
            cfg = _cli_cfg(args)
            from .core.heartbeat import Escalator
            esc = Escalator(store, cfg=cfg)
            print(f"  间隔       {cfg.heartbeat.interval_seconds}s")
            print(f"  今日调用   {esc.used()} / {cfg.heartbeat.max_llm_calls_per_day}")
            print(f"  各步       mood {cfg.heartbeat.mood_seconds}s"
                  f" / tier {cfg.heartbeat.tier_seconds}s"
                  f" / consolidate {cfg.heartbeat.consolidate_hour:02d}:00")
        if getattr(args, "ledger", False):
            from .core.ledger import format_stats as format_ledger
            session = getattr(args, "session", None) or ""
            print("\n奖励账簿（自主动作的预期 vs 结果）")
            text = format_ledger(store.ledger_stats(session),
                                 store.regrets(session, limit=5) if session else [])
            for line in text.splitlines():
                print(f"  {line}")
        if getattr(args, "disk", False):
            _print_disk(store, db)
    finally:
        store.close()
    return 0


def _print_disk(store, db: Path) -> None:
    """磁盘占用明细（`hippo stats --disk`）。

    三个数缺一不可，因为它们回答三个不同的问题：

        活数据  删掉了多少（归档/清理的效果）
        文件    现在占多少（要不要 VACUUM）
        freelist 白占多少（VACUUM 能收回多少）

    只报文件大小会得出"归档没生效"的结论——SQLite 删行不缩文件，被删的页
    进 freelist 等着复用。只报活数据会得出"VACUUM 没用"的结论。
    """
    st = store.page_stats()
    print(f"  页 {st['pages']} × {st['page_size']}B"
          f"   活数据 {st['live'] / 1024:.0f} KB"
          f"   空闲页 {st['freelist']}"
          f"（{st['freelist'] * st['page_size'] / 1024:.0f} KB 可回收）")
    adir = db.parent / "archive"
    files = sorted(adir.glob("mem-*.db")) if adir.exists() else []
    if not files:
        print("  归档库 无")
        return
    tot = sum(f.stat().st_size for f in files)
    print(f"  归档库 {len(files)} 个文件  {tot / 1024:.0f} KB"
          f"   主库 {st['total'] / 1024:.0f} KB")
    for f in files:
        print(f"    {f.name:<24} {f.stat().st_size / 1024:>7.0f} KB")


def cmd_budget(args: argparse.Namespace) -> int:
    """M27.3：看预算 / 手动恢复。

    `hippo budget reset` 只写一个时间戳，不删账。删 metrics 会让
    "这个月到底花了多少"永久失真，而重置要的只是"从此刻起重新算"。
    """
    from .core.budget import check as budget_check
    from .core.budget import format_status, reset as budget_reset

    store = Store.open(_cli_db(args), _cli_cfg(args))
    try:
        if args.action == "reset":
            ts = budget_reset(store)
            print(f"已重置：从 {time.strftime('%m-%d %H:%M:%S', time.localtime(ts))} 起重新计数"
                  f"（历史用量仍留在 metrics 里）")
        print(format_status(budget_check(store, _cli_cfg(args))))
    finally:
        store.close()
    return 0


def cmd_remember(args: argparse.Namespace) -> int:
    store = Store.open(_cli_db(args), _cli_cfg(args))
    try:
        text = " ".join(args.text)
        tokens = args.keywords.split(",") if args.keywords else []
        eid = store.add_event(
            session=args.session, raw=text,
            summary=args.summary or text[:60],
            keywords=tokens or text.split()[:6],
            kind=args.kind, pinned=1 if args.pin else 0,
        )
        print(f"已写入事件 #{eid}")
    finally:
        store.close()
    return 0


def cmd_why(args: argparse.Namespace) -> int:
    """一句话为什么被放行 / 挡掉。

    调词表时最常问的两个问题是"这条怎么没抽"和"这条凭什么抽"。
    没有这个命令，每次都得写一段 python 脚本去 import prescreen。
    """
    from .core.prescreen import EntityIndex, explain, load_rules

    text = " ".join(args.text)
    try:
        cfg = _cli_cfg(args)
        rules = load_rules(cfg.extract.lexicon_path or None)
    except Exception:  # noqa: BLE001
        rules = load_rules()

    idx = None
    db = _cli_db(args)
    if Path(db).exists():
        try:
            with Store.open(db) as store:
                idx = EntityIndex.from_store(store, args.session)
        except Exception:  # noqa: BLE001
            idx = None

    n = len(idx) if idx else 0
    print(explain(text, entities=idx, prev_assistant=args.prev, rules=rules))
    print(f"  文本长度 {len(text)}　实体词表 {n} 条　规则文件 {rules.source}")
    return 0


def cmd_recall(args: argparse.Namespace) -> int:
    """调试检索。

    四档，从粗到细：
      --explain  只解释"这句话被读成了什么样"（谁 / 什么时候 / 要不要历史）
      --l1       跑 L1 分类层，看砍到多少条、花多久
      默认       跑 L1 → L2，看最终会进 prompt 的那 8 条
      --raw      再跑 L3，把这些条目真正要注入的文本打出来（含原话）
    """
    from .core.drill import SKIP_TEXT, format_event
    from .core.drill import drill
    from .core.rank import explain as l2_explain
    from .core.rank import l2_search
    from .core.retrieve import explain, l1_candidates, l1_facts, parse_query

    try:
        cfg = _cli_cfg(args)
    except Exception as exc:  # noqa: BLE001
        # 配置坏了不该让 `recall` 整个不能用：它正是排查配置问题时要用的命令。
        # 降级成 None = 用代码里的默认值，并显式告诉用户"这不是你的配置"。
        print(f"配置读不出来（{exc}），这次用默认值跑。")
        cfg = None
    store = Store.open(_cli_db(args), cfg)
    try:
        query = " ".join(args.query)
        q = parse_query(query, args.session, store)

        def _deep() -> None:
            """归档库查询。只在 --deep 时跑——它要 ATTACH 一遍所有归档文件。

            输出带 id 和文件名，因为下一步动作一定是 `hippo restore --id`。
            """
            if not args.deep:
                return
            hits = store.search_archive(query, limit=5)
            if not hits:
                print("--- 归档库 --- 没命中（一年前的冷记忆里也没有）")
                return
            print(f"--- 归档库 --- 命中 {len(hits)} 条（不参与正常召回，"
                  f"要拉回来用 `hippo restore --id`）")
            for h in hits:
                day = time.strftime("%Y-%m-%d", time.localtime(h["event_time"]))
                print(f"  [{h['archived_id']}] {day} {h['raw'][:60]}")

        if args.explain:
            print(explain(q))

        if args.explain and not args.l1:
            return 0

        if args.l1:
            res = l1_candidates(store, args.session, q)
            print(explain(q, res))
            facts = l1_facts(store, args.session, q)
            if facts:
                print("facts：" + "  ".join(f"{f.key}={f.value}" for f in facts))
            _deep()
            return 0

        res = l2_search(store, args.session, query, query=q, limit=args.limit)
        out = drill(store, res, text=query) if args.raw else None
        print(l2_explain(res, drilled=out))
        if out is not None:
            if not out.drilled:
                why = out.skipped[0][1] if out.skipped else "empty"
                print(f"（原文层未触发：{SKIP_TEXT.get(why, why)}）")
            # 注入预览：这就是 M13 会拼进 prompt 的东西。调试时唯一可信的
            # "模型到底看到了什么"，比看数据库里的字段可靠。
            print("--- 注入预览 ---")
            for it in res.items:
                print(format_event(it.event, it.depth, body=it.raw_text or None))
        _deep()
        return 0
    finally:
        store.close()


def cmd_traits(args: argparse.Namespace) -> int:
    """看某个人的角色卡，或列出全部实体。

    这张卡是 AI 眼里的"你朋友"。用户问"它凭什么觉得我讨厌猫"时，
    唯一能回答的就是这个命令：每一行后面挂着证据事件 id。
    """
    from .core.card import render_card

    store = Store.open(_cli_db(args), _cli_cfg(args))
    try:
        if args.entity:
            e = store.find_entity(args.session, args.entity)
            if e is None:
                print(f"没找到「{args.entity}」。试试 `hippo traits` 看全部。")
                return 1
            traits = store.list_traits(e.id, active_only=False)
            print(render_card(e, traits))
        else:
            ents = store.list_entities(args.session)
            if not ents:
                print("还没有任何实体。")
                return 0
            for e in ents:
                n = len(store.list_traits(e.id))
                print(f"#{e.id:<3} {e.canonical:<10} {e.type:<7} traits={n:<3} conf={e.confidence:.2f}")
    finally:
        store.close()
    return 0


def cmd_merge(args: argparse.Namespace) -> int:
    """手动把两个实体并成一个。合并不可逆，所以必须显式给 id。"""
    store = Store.open(_cli_db(args), _cli_cfg(args))
    try:
        stats = store.merge_entities(args.src, args.dst)
        print(f"已把 #{args.src} 并入 #{args.dst}：{stats}")
    except Exception as exc:  # noqa: BLE001
        print(f"合并失败：{exc}")
        return 1
    finally:
        store.close()
    return 0


def cmd_facts(args: argparse.Namespace) -> int:
    """看当前事实，或某个时间点的事实。

    `--at` 是这一节的重点：不给人翻历史的命令，
    "旧值留着"就只是个数据库特性，用户永远用不上。
    """
    from datetime import datetime

    from .core.timeparse import parse_when

    store = Store.open(_cli_db(args), _cli_cfg(args))
    try:
        when = None
        if args.at:
            p = parse_when(args.at)
            if p is None:
                print(f"看不懂「{args.at}」。试试 `--at 2026-03-01`。")
                return 1
            when = p.ts

        if when is not None:
            key = args.key
            if not key:
                print("按时间查需要给 key，例如 `hippo facts city --at 去年冬天`。")
                return 1
            f = store.fact_as_of(args.session, key, when)
            if f is None:
                print(f"{datetime.fromtimestamp(when):%Y-%m-%d} 时没有 {key} 的记录。")
                return 0
            print(f"{datetime.fromtimestamp(when):%Y-%m-%d}  "
                  f"{f.key} = {f.value}"
                  f"（记录于 {datetime.fromtimestamp(f.valid_from):%Y-%m-%d}）")
            return 0

        rows = store.list_facts(args.session)
        if not rows:
            print("还没有任何事实。")
            return 0
        for f, who in rows:
            flag = "" if f.valid_to is None else "  (历史)"
            print(f"{f.key:<12} {f.value:<22} {who or '用户':<8}{flag}")
    finally:
        store.close()
    return 0
