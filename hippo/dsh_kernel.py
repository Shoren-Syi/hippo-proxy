"""DSH 插件内核（M29）：给 DSH 插件用的最小 HTTP 接口。

与代理形态（`hippo serve`）共用同一套 core，但不走 OpenAI 协议：
插件只发三种请求：

    POST /event     {"session", "role", "text"}   写一轮（user / assistant）
    POST /assemble  {"session", "text"}           返回本轮记忆文本
    GET  /health                                   就绪探针

自动抽取：写满 `every_n_turns` 轮后后台抽一次（失败只记日志，不阻塞对话）。

为什么单独写一个内核而不是复用 proxy：
代理入口是 OpenAI 协议，DSH 插件不经过 HTTP 客户端，它直接拿到宿主事件。
把「事件 → 写库」和「组装 → 注入」拆成两个小接口，插件壳只做搬运。

启动（插件壳负责，用户不需要手跑）：

    python -m hippo.dsh_kernel --db ~/.hippo/mem.db --port 8766 --api-key sk-...
"""

from __future__ import annotations

import argparse
import asyncio
import os
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from typing import Literal
from pydantic import BaseModel, Field

from . import __version__
from .config import Config, load_config
from .core.budget import check as budget_check
from .core.encode import Encoder
from .core.extractor import Extractor
from .core.pack import pack
from .core.store import Store
from .log import get_logger, setup

log = get_logger("dsh_kernel")

_BOARD_HTML = Path(__file__).resolve().parent / "data" / "board.html"

from .dsh_routes import (
    AssembleBody, EventBody, _open_store, _watch_parent,
    register_board_routes, register_qq_routes,
)

def create_kernel(cfg: Config, api_key: str = "", instance_id: str = "") -> FastAPI:
    """构造内核 app。cfg.db_path 必须是绝对路径。"""
    db = Path(cfg.db_path).expanduser()

    def _run_maintenance(*, force: bool = False) -> dict:
        """权重/tier 重算 + 本地巩固。纯本地，不调模型。

        以前这两件事只在 CLI 里，插件运行期从不执行——"设计了但没用"。
        现在默认每天跑一次，也可以在面板里点"立即维护"强制跑。
        """
        from .core.consolidate import run as consolidate_run
        from .core.dynamics import recompute

        mcfg = cfg.maintenance
        bcfg = cfg.backup
        out_backup = None
        if bcfg.enabled and bcfg.daily:
            try:
                from .core import backup as backup_mod
                made = backup_mod.ensure_daily(db, keep=int(bcfg.keep))
                out_backup = str(made) if made else "今天已备份"
            except Exception as exc:  # noqa: BLE001 - 备份失败不影响维护
                log.warning("kernel.backup.failed", extra={"fields": {"err": repr(exc)[:120]}})
                out_backup = f"失败：{exc}"[:120]
        if not mcfg.enabled and not force:
            return {"ok": True, "skipped": "disabled", "backup": out_backup}
        now = int(time.time())
        out: dict = {"ok": True, "recompute": None, "consolidate": [], "backup": out_backup}
        store = _store()
        try:
            last_rec = int(store.get_state("", "last_recompute_at", "0") or 0)
            if force or now - last_rec >= mcfg.recompute_hours * 3600:
                rep = recompute(store, cfg=cfg.weight)
                store.set_state("", "last_recompute_at", str(now))
                out["recompute"] = rep.line()
            sessions = store.list_turn_sessions()
            last_con = int(store.get_state("", "last_consolidate_at", "0") or 0)
            if force or now - last_con >= mcfg.consolidate_hours * 3600:
                for session in sessions:
                    try:
                        rep = consolidate_run(store, session)   # summarizer=None：只做结构合并
                        out["consolidate"].append(rep.line())
                    except Exception as exc:  # noqa: BLE001 - 单个会话失败不影响其它
                        log.warning("kernel.maintain.consolidate_failed",
                                    extra={"fields": {"session": session, "err": repr(exc)[:120]}})
                store.set_state("", "last_consolidate_at", str(now))
        finally:
            store.close()
        log.info("kernel.maintain.done", extra={"fields": {"force": force}})
        return out

    async def _heartbeat_loop(app: FastAPI) -> None:
        """心跳循环：作者设计的六步（plans/doubts/mood/tier/consolidate/curiosity）。

        `core/heartbeat.py` 的文档写着"宿主在 lifespan 里起一个 task"，
        但插件里从来没起过——等于这些定时步骤全部没跑。这里补上：
        按 `heartbeat.interval_seconds`（默认 60s）tick；结构上没有 await LLM，
        升级/巩固都不额外花钱。每日备份顺带在这里检查。
        """
        interval = max(15, int(getattr(cfg.heartbeat, "interval_seconds", 60)))
        await asyncio.sleep(10)
        while True:
            try:
                def beat() -> dict:
                    store = _store()
                    try:
                        from .core.heartbeat import Heartbeat
                        hb = Heartbeat(store, cfg=cfg)
                        rep = hb.tick()
                        if cfg.backup.enabled and cfg.backup.daily:
                            try:
                                from .core import backup as backup_mod
                                backup_mod.ensure_daily(db, keep=int(cfg.backup.keep))
                            except Exception as exc:  # noqa: BLE001
                                log.warning("kernel.backup.daily_failed",
                                            extra={"fields": {"err": repr(exc)[:120]}})
                        return {"ticks": 1, "steps": len(rep.steps),
                                "errors": rep.errors,
                                "llm_calls": int(hb.counts.get("llm_calls", 0))}
                    finally:
                        store.close()

                await asyncio.to_thread(beat)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 心跳失败不许拖垮内核
                log.warning("kernel.heartbeat.failed", extra={"fields": {"err": repr(exc)[:160]}})
            await asyncio.sleep(interval)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db.parent.mkdir(parents=True, exist_ok=True)
        setup(log_dir=db.parent / "logs")
        with _open_store(db, cfg):  # 首次启动跑迁移；已存在则幂等
            pass
        app.state.extract_tasks = set()
        app.state.dirty_sessions = set()
        app.state.api_key = api_key
        log.info("kernel.ready", extra={"fields": {"db": str(db), "version": __version__}})
        # 摘要后台补写：DSH 很少走 /drain，只靠它等于永远不生成。
        app.state.digest_task = asyncio.create_task(_digest_loop(app))
        app.state.maintain_task = asyncio.create_task(_heartbeat_loop(app))
        yield
        app.state.maintain_task.cancel()
        with suppress(asyncio.CancelledError):
            await app.state.maintain_task
        app.state.digest_task.cancel()
        with suppress(asyncio.CancelledError):
            await app.state.digest_task
        for task in list(app.state.extract_tasks):
            task.cancel()

    app = FastAPI(title="hippo-dsh-kernel", lifespan=lifespan)
    @app.middleware("http")
    async def local_browser_boundary(request: Request, call_next):
        # localhost 并非认证：拒绝 DNS 重绑定和其他网站发起的跨源请求。
        # 无 Origin 的本机宿主进程仍可访问；本机其他进程不在此边界内。
        host = request.headers.get("host", "")
        try:
            parsed = urlsplit("http://" + host)
            allowed_host = (parsed.hostname in {"127.0.0.1", "localhost", "::1"}
                            and not parsed.username and not parsed.password
                            and not parsed.path and not parsed.query and not parsed.fragment)
            _ = parsed.port  # 拒绝非法端口
        except ValueError:
            allowed_host = False
        origin = request.headers.get("origin")
        if not allowed_host or (origin is not None and origin.lower() != f"http://{host}".lower()):
            return PlainTextResponse("Forbidden", status_code=403)
        return await call_next(request)
    app.state.db = db
    app.state.cfg = cfg

    def _store() -> Store:
        return _open_store(db, cfg)

    register_board_routes(
        app,
        _store,
        cfg,
        db=db,
        api_key=api_key,
        instance_id=instance_id,
        maintenance_fn=_run_maintenance,
    )

    @app.post("/event")
    async def event(body: EventBody) -> dict:
        if not body.text.strip():
            return {"ok": True, "skipped": "empty"}
        store = _store()
        try:
            text = body.text
            # 重复投递幂等：DSH 重试、会话重放、用户重复粘贴都会把同一条再送一遍。
            # 只对**有实质内容的长消息**（>=8 字）做去重——"嗯""好"这种短句
            # 用户本来就会连发，不能被吞掉。
            last = store.last_turn(body.session)
            if len(text.strip()) >= 8 and last == (body.role, text):
                log.info("kernel.event.duplicate", extra={"fields": {"session": body.session}})
                return {"ok": True, "skipped": "duplicate"}
            store.add_turns(body.session, [(body.role, text, 0)])
            # 被动纠正：只从用户这句话里认"旧值→新值"，静默修正已有事实。
            # 不调模型、不改提示词、不加延迟（一次正则 + 一条库查询）。
            if body.role == "user":
                from .core.reflect import apply_corrections, parse_correction
                pairs = parse_correction(text)
                if pairs:
                    applied = apply_corrections(store, body.session, pairs,
                                                cfg=cfg, now=int(time.time()))
                    if applied:
                        log.info("kernel.correction.applied",
                                 extra={"fields": {"session": body.session,
                                                   "n": len(applied)}})
        finally:
            store.close()
        _maybe_extract(app, body.session)
        return {"ok": True}

    @app.post("/assemble")
    async def assemble(body: AssembleBody) -> dict:
        # pack 是同步的（检索 + 装配 + SQLite 读）。20 并发时如果直接跑在
        # 事件循环上，p95 会被同步点拖到 700ms+；丢线程池后并发不再互相堵。
        def _do() -> dict:
            store = _store()
            try:
                degrade = False
                try:
                    degrade = budget_check(store, cfg).degraded
                except Exception as exc:  # noqa: BLE001
                    log.warning("kernel.budget.failed", extra={"fields": {"err": repr(exc)}})
                pres = pack(store, body.session, body.text, cfg=cfg, degrade=degrade)
                return {
                    "ok": True,
                    "text": pres.text,
                    "tokens": pres.total_tokens,
                    "degraded": pres.degraded,
                    "trigger": pres.trigger.reason if pres.trigger else "",
                }
            except Exception as exc:  # noqa: BLE001
                # 组装失败 = 这一轮没有记忆，绝不能影响对话
                log.warning("kernel.assemble.failed", extra={"fields": {"err": repr(exc)}})
                return {"ok": False, "text": "", "tokens": 0, "error": repr(exc)}
            finally:
                store.close()

        return await asyncio.to_thread(_do)

    @app.post("/extract")
    async def extract(session: str = "", force: bool = False) -> dict:
        task = _start_extract(app, session, force=force)
        return {"ok": True, "started": bool(task)}

    @app.post("/drain")
    async def drain() -> dict:
        """Give already accepted background work a bounded shutdown window."""
        deadline = asyncio.get_running_loop().time() + 30
        _pump_extract(app)
        # 会话结束时补一条摘要：每个会话一次调用，成本有界。
        if app.state.api_key:
            try:
                await _refresh_digests(app)
            except Exception as exc:  # noqa: BLE001
                log.warning("kernel.digest.failed", extra={"fields": {"err": repr(exc)[:160]}})
        while app.state.extract_tasks:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                break
            await asyncio.wait(app.state.extract_tasks.copy(), timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
            await asyncio.sleep(0)  # run completion callbacks before inspecting the queue
        return {"ok": not bool(app.state.extract_tasks), "remaining": len(app.state.extract_tasks)}

    async def _refresh_digests(app: FastAPI) -> None:
        """给"已经有内容但还没摘要"的会话补一条。"""
        from .core.digest import build_digest, get_digest
        store = _store()
        try:
            sessions = store.list_turn_sessions()
            for session in sessions:
                if get_digest(store, session):
                    continue
                if store.pending_turn_count(session) == 0 and store.get_turns(session, limit=2):
                    continue
        finally:
            store.close()
        async with httpx.AsyncClient(
                timeout=httpx.Timeout(connect=10.0, read=cfg.extract.timeout, write=30.0, pool=10.0),
        ) as client:
            store = _store()
            try:
                for session in sessions:
                    if get_digest(store, session):
                        continue
                    await build_digest(store, session, cfg, client, app.state.api_key)
            finally:
                store.close()

    register_qq_routes(app, _store)

    async def _digest_loop(app: FastAPI) -> None:
        """每 60 秒看一眼：哪些会话该补/重写摘要了。

        成本边界：同一条会话最短 refresh_minutes 才重写一次；
        攒够 min_new_turns 才在活跃期生成，否则等它静下来（idle_minutes）。
        """
        from .core.digest import build_digest, get_digest, need_refresh, read_meta, save_meta
        while True:
            await asyncio.sleep(60)
            if not app.state.api_key or not cfg.digest.enabled:
                continue
            try:
                store = _store()
                try:
                    sessions = store.list_turn_sessions()
                    now = int(time.time())
                    todo: list[tuple[str, int]] = []
                    for session in sessions:
                        last_idx = store.last_turn_idx(session)
                        if not need_refresh(last_idx=last_idx, meta=read_meta(store, session),
                                            now=now, cfg=cfg):
                            continue
                        todo.append((session, last_idx))
                finally:
                    store.close()
                if not todo:
                    continue
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(connect=10.0, read=cfg.extract.timeout,
                                          write=30.0, pool=10.0),
                ) as client:
                    for session, last_idx in todo:
                        store = _store()
                        try:
                            text = await build_digest(store, session, cfg, client,
                                                      app.state.api_key)
                            if text:
                                save_meta(store, session, idx=last_idx, at=int(time.time()))
                        finally:
                            store.close()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 后台任务不许把内核带崩
                log.warning("kernel.digest.loop_failed", extra={"fields": {"err": repr(exc)[:160]}})

    def _maybe_extract(app: FastAPI, session: str) -> None:
        """Remember work arriving during an active extraction, including other sessions."""
        if not app.state.api_key:
            return
        app.state.dirty_sessions.add(session)
        _pump_extract(app)

    def _pump_extract(app: FastAPI) -> None:
        if not app.state.api_key or app.state.extract_tasks:
            return
        while app.state.dirty_sessions:
            session = app.state.dirty_sessions.pop()
            try:
                store = _store()
                try:
                    pending = store.pending_turns(session)
                    first = store.extracted_turn_count(session) == 0
                finally:
                    store.close()
            except Exception as exc:  # noqa: BLE001
                log.warning("kernel.pending.failed", extra={"fields": {"err": repr(exc)}})
                continue
            from .core.extractor import extract_threshold
            need = extract_threshold(cfg, first=first)
            if (not pending or pending[-1].role != "assistant"
                    or sum(t.role == "user" for t in pending) < need):
                continue
            _start_extract(app, session, force=False)
            return

    def _start_extract(app: FastAPI, session: str, *, force: bool) -> asyncio.Task | None:
        async def run() -> None:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(connect=10.0, read=cfg.extract.timeout,
                                      write=30.0, pool=10.0),
            ) as client:
                store = _store()
                try:
                    ex = Extractor(store, cfg, Encoder(cfg, client, app.state.api_key))
                    sessions = [session] if session else store.list_sessions()
                    for s in sessions:
                        rep = await ex.run(s, force=force)
                        log.info("kernel.extract.done", extra={"fields": {
                            "session": s, "windows": len(rep.results),
                            "events": rep.events, "cost": rep.cost}})
                except Exception as exc:  # noqa: BLE001
                    log.warning("kernel.extract.failed", extra={"fields": {"err": repr(exc)}})
                finally:
                    store.close()

        try:
            task = asyncio.get_running_loop().create_task(run())
        except RuntimeError:
            return None
        app.state.extract_tasks.add(task)
        task.add_done_callback(lambda t: app.state.extract_tasks.discard(t))
        task.add_done_callback(lambda _t: _pump_extract(app))
        return task

    return app


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="hippo.dsh_kernel",
                                description="DSH 插件内核（本地 HTTP）")
    p.add_argument("--db", default="", help="记忆库路径（默认 ~/.hippo/mem.db）")
    p.add_argument("--config", default="", help="config.yaml 路径（默认跟着 db 目录）")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8766)
    p.add_argument("--api-key", default="", help="抽取用 DeepSeek key（空=不抽取）")
    p.add_argument("--parent-pid", type=int, default=0,
                   help="宿主进程退出时内核跟着退（防孤儿）")
    a = p.parse_args(argv)

    cfg = load_config(a.config or None) if a.config else load_config()
    if a.db:
        cfg.db_path = str(Path(a.db).expanduser())
    elif not Path(cfg.db_path).expanduser().is_absolute():
        cfg.db_path = str(Path.home() / ".hippo" / "mem.db")

    if a.parent_pid:
        import threading

        threading.Thread(target=_watch_parent, args=(a.parent_pid,), daemon=True).start()

    import uvicorn

    # keep-alive 必须比"最长一次阻塞"长。
    #
    # 实测：两个实例同时写同一个库时，SQLite 的 busy_timeout 是 5 秒，
    # 而 uvicorn 默认 keep_alive 也是 5 秒——请求正好卡在锁上时，服务端
    # 认为连接空闲并关掉它，客户端拿到的是 ReadError(''), 那条对话就丢了。
    # 300 次并发写丢 1 条，看起来是"偶发"，其实是两把 5 秒的刀撞在一起。
    uvicorn.run(create_kernel(cfg, api_key=a.api_key or os.environ.get("HIPPO_EXTRACT_API_KEY", ""),
                              instance_id=os.environ.get("HIPPO_KERNEL_INSTANCE", "")), host=a.host, port=a.port,
                log_level="warning", access_log=False, timeout_keep_alive=75)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
