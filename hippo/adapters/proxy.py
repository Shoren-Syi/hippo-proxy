"""OpenAI 兼容代理（M2）。

目标只有一个：**让客户端改一行 base_url 就能用，且感觉不到中间多了一层。**

    client = OpenAI(base_url="http://localhost:8787/v1", api_key="sk-...")

M2 阶段这里是**纯透传**：不改 messages、不改参数、不动 model。
唯一的例外是 `stream_options.include_usage`（见 _inject_stream_options），
因为不加它就拿不到 usage，成本统计全部归零 —— 那是后面所有优化的前提。

三个不做的事，都是刻意的：
  - 不缓存响应（会破坏流式体感）
  - 不改写 prompt（M13 才接 pack，那时也只追加、不改写）
  - 不阻塞响应写库（记忆写入必须 fire-and-forget）
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from .. import __version__
from ..config import Config, load_config
from ..core import turns as turnlog
from ..core.budget import check as budget_check
from ..core.db import connect as connect_db
from ..core.curiosity import Curiosity
from ..core.heartbeat import Heartbeat
from ..core.store import Store
from ..core.telemetry import Span, record_metric
from ..core.pack import inject, pack
from ..core.turns import pick_user_text
from ..log import bind, get_logger
from .session import identify

log = get_logger("proxy")

from .proxy_stream import (
    ChatRequest, StreamAccumulator, _HOP_BY_HOP, _TurnSink,
    _endpoint, _extract_job, _forward_headers, _inject_stream_options,
    _recent_turns, _relay, _respond_unary, _schedule_extract,
)

def create_app(
    config: Config | None = None,
    *,
    store_path: str | Path | None = None,
    upstream: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    cfg = config or load_config()
    db_path = Path(store_path) if store_path else cfg.db_file

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # upstream 为 None 时走真实网络；测试注入 MockTransport
        # 常驻写连接：新建连接的页缓存冷启动要 4.5ms，复用后 0.03ms。
        # 这 4.5ms 发生在客户端关连接之前，是实打实的体感。
        app.state.writer = (connect_db(db_path, check_same_thread=False)
                            if Path(db_path).exists() else None)
        app.state.client = httpx.AsyncClient(
            transport=upstream,
            timeout=httpx.Timeout(connect=10.0, read=cfg.deepseek.timeout,
                                 write=30.0, pool=10.0),
            limits=httpx.Limits(max_connections=64, max_keepalive_connections=16),
        )
        # ---- M5.4 抽取相关状态 ----
        app.state.extract_enabled = bool(cfg.extract.enabled and app.state.writer is not None)
        app.state.extract_tasks: set[asyncio.Task] = set()
        app.state.extract_running: set[str] = set()
        # M27.3：最近一轮算出来的预算状态。抽取调度读它，而不是自己再查一遍库
        # （抽取每轮都会被问一次，多一次聚合没必要）。没有请求就没有抽取，
        # 所以这个缓存不会被"过期状态"误导。
        app.state.degraded = False
        # 客户端可能只在 Authorization 头里带 key、配置里没有。
        # 抽取是后台任务，拿不到那个头，所以按 session 记住最近一次的 key。
        # 只放内存，不落盘、不进日志。
        app.state.session_keys: dict[str, str] = {}

        # ---- M24 心跳：60s 一轮，六步全是 SQL/算术，唯一花钱的口是
        # Escalator（白名单 + 日上限）。首轮延迟一个周期：生产上晚 60 秒
        # 没有区别，但集成测试往往活不过 60 秒，心跳若立刻跑就会在
        # 别人的断言中间改 tier。
        app.state.hb = None
        app.state.hb_task = None
        app.state.hb_stop = asyncio.Event()
        hb_cfg = getattr(cfg, "heartbeat", None)
        if (app.state.writer is not None and hb_cfg is not None
                and int(getattr(hb_cfg, "interval_seconds", 60)) > 0):
            # 好奇挂在心跳的同一条 60s tick 上，不另造定时器（M24 的交代）。
            # 只读约束（M25.3）在 curiosity 内部：它只负责"准备问题"，
            # 从来不调模型、不写记忆。
            store_for_hb = Store(app.state.writer)
            engine = Curiosity(store_for_hb, cfg)
            app.state.hb = Heartbeat(store_for_hb, cfg=cfg,
                                     on_curiosity=engine.tick)
            app.state.hb_task = asyncio.create_task(
                app.state.hb.run_forever(stop=app.state.hb_stop,
                                         first_delay=app.state.hb.tick_seconds))
        log.info("proxy.start", extra={"fields": {
            "db": str(db_path), "upstream": cfg.deepseek.base_url,
            "mock": upstream is not None, "extract": app.state.extract_enabled,
        }})
        try:
            yield
        finally:
            # 抽取任务不阻塞响应，但**不能悄悄丢掉**：一条聊到一半的窗口
            # 如果被 shutdown 掐断，那段对话就永远不会进记忆。
            pending = [t for t in app.state.extract_tasks if not t.done()]
            if pending:
                log.info("extract.drain", extra={"fields": {"n": len(pending)}})
                try:
                    await asyncio.wait(pending, timeout=15)
                except Exception:  # noqa: BLE001
                    pass
            # 心跳先停再关连接：反过来的话，正在跑的 tick 会撞上
            # "database is closed"，而它只是关机过程中的噪声，不该记 ERROR。
            if app.state.hb_task is not None:
                app.state.hb_stop.set()
                try:
                    await asyncio.wait_for(app.state.hb_task, timeout=1.0)
                except (asyncio.TimeoutError, asyncio.CancelledError):
                    app.state.hb_task.cancel()
            await app.state.client.aclose()
            if app.state.writer is not None:
                app.state.writer.close()

    app = FastAPI(title="hippo-proxy", version=__version__, lifespan=lifespan)
    app.state.cfg = cfg
    app.state.db_path = db_path
    board_html_path = Path(__file__).resolve().parent.parent / "data" / "board.html"

    def _open_store() -> Store:
        return Store.open(db_path, cfg)

    def _persist(span: Span) -> None:
        """埋点写库。失败只告警——统计坏了不该影响聊天。"""
        try:
            record_metric(db_path, span, pricing=cfg.pricing.as_dict())
        except Exception as exc:  # noqa: BLE001
            log.warning("metric.write.failed", extra={"fields": {
                "req_id": span.req_id, "err": str(exc)}})

    # ------------------------------------------------------------------ visual board
    @app.get("/")
    async def root():
        from fastapi.responses import RedirectResponse
        return RedirectResponse(url="/board")

    @app.get("/board")
    async def board_page() -> Response:
        from fastapi.responses import HTMLResponse
        try:
            return HTMLResponse(board_html_path.read_text(encoding="utf-8"))
        except OSError:
            return HTMLResponse("<h1>board.html not found</h1>", status_code=404)

    @app.get("/board/data")
    async def board_data() -> dict[str, Any]:
        if not db_path.exists():
            return {
                "ok": True,
                "standalone": True,
                "extraction_configured": bool(cfg.extract.enabled and cfg.resolve_api_key(None)),
                "db": str(db_path),
                "counts": {"events": 0, "facts": 0, "entities": 0, "turns": 0, "doubts": 0},
                "nodes": [],
                "edges": [],
                "doubts": [],
            }
        store = _open_store()
        try:
            snap = store.board_snapshot()
            snap["db"] = str(db_path)
            has_key = bool(cfg.resolve_api_key(None) or app.state.session_keys)
            return {
                "ok": True,
                "standalone": True,
                "extraction_configured": bool(cfg.extract.enabled and has_key),
                **snap,
            }
        except Exception as exc:  # noqa: BLE001
            log.warning("proxy.board.failed", extra={"fields": {"err": repr(exc)}})
            return {"ok": False, "error": repr(exc)}
        finally:
            store.close()

    @app.get("/stats")
    async def stats() -> dict[str, Any]:
        if not db_path.exists():
            return {"ok": True, "version": __version__, "db": str(db_path), "counts": {}}
        store = _open_store()
        try:
            data = store.stats_summary()
        finally:
            store.close()
        has_key = bool(cfg.resolve_api_key(None) or app.state.session_keys)
        data.update({
            "ok": True,
            "version": __version__,
            "db": str(db_path),
            "extract_configured": bool(cfg.extract.enabled and has_key),
            "digest_enabled": bool(getattr(cfg.digest, "enabled", True)),
            "extract_model": str(getattr(cfg.deepseek, "extract_model", "")),
            "retry_empty": bool(getattr(cfg.extract, "retry_empty", False)),
        })
        return data

    @app.post("/backup")
    async def make_backup() -> dict[str, Any]:
        from ..core import backup as backup_mod
        try:
            target = backup_mod.backup(db_path, keep=int(cfg.backup.keep))
            files = backup_mod.list_backups(target.parent)
            return {
                "ok": True, "path": str(target), "name": target.name,
                "size": target.stat().st_size, "count": len(files),
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": repr(exc)[:200]}

    @app.get("/backups")
    async def list_backups_route() -> dict[str, Any]:
        from ..core import backup as backup_mod
        try:
            bdir = backup_mod.backups_dir_for(db_path)
            items = [
                {"name": p.name, "size": p.stat().st_size, "mtime": int(p.stat().st_mtime)}
                for p in backup_mod.list_backups(bdir)
            ]
            items.sort(key=lambda x: x["mtime"], reverse=True)
            return {"ok": True, "items": items, "dir": str(bdir)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": repr(exc)[:200]}

    @app.post("/restore")
    async def restore_backup(name: str) -> dict[str, Any]:
        from ..core import backup as backup_mod
        try:
            path = backup_mod.backups_dir_for(db_path) / name
            if not path.exists():
                return {"ok": False, "error": "backup not found"}
            if app.state.extract_tasks:
                return {"ok": False, "error": "extraction in progress, try again shortly"}
            target = backup_mod.restore(db_path, path)
            return {"ok": True, "db": str(target), "hint": "Restart hippo serve to reopen connections"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": repr(exc)[:200]}

    @app.post("/maintain")
    async def maintain(force: bool = True) -> dict[str, Any]:
        def _do() -> dict[str, Any]:
            from ..core.consolidate import run as consolidate_run
            from ..core.dynamics import recompute
            if not db_path.exists():
                return {"ok": True, "skipped": "no_db"}
            out: dict[str, Any] = {"ok": True, "recompute": None, "consolidate": []}
            store = _open_store()
            try:
                rep = recompute(store, cfg=cfg.weight)
                out["recompute"] = rep.line()
                for s in store.list_turn_sessions():
                    try:
                        out["consolidate"].append(consolidate_run(store, s).line())
                    except Exception as exc:  # noqa: BLE001
                        log.warning("proxy.maintain.consolidate_failed",
                                    extra={"fields": {"session": s, "err": repr(exc)[:120]}})
            finally:
                store.close()
            return out
        return await asyncio.to_thread(_do)

    @app.get("/favicon.ico")
    async def favicon() -> Response:
        return Response(status_code=204)

    # ------------------------------------------------------------------ health
    @app.get("/health")
    async def health() -> JSONResponse:
        db_state = "missing"
        try:
            from ..core.store import Store
            if db_path.exists():
                with Store.open(db_path) as s:
                    s.ping()
                db_state = "ok"
            else:
                db_state = "missing"
        except Exception as exc:  # noqa: BLE001
            db_state = f"error: {exc}"
        return JSONResponse({
            "status": "ok" if db_state == "ok" else "degraded",
            "db": db_state,
            "version": __version__,
        })

    # ------------------------------------------------------------------ models
    @app.get("/v1/models")
    async def models() -> dict[str, Any]:
        known = [
            {"id": "deepseek-flash", "object": "model", "owned_by": "deepseek"},
            {"id": "deepseek-v4-pro", "object": "model", "owned_by": "deepseek"},
            {"id": "deepseek-chat", "object": "model", "owned_by": "deepseek"},
            {"id": "deepseek-reasoner", "object": "model", "owned_by": "deepseek"},
        ]
        cfg_model = str(getattr(cfg.deepseek, "model", "") or "").strip()
        if cfg_model and all(m["id"] != cfg_model for m in known):
            known.insert(0, {"id": cfg_model, "object": "model", "owned_by": "upstream"})
        return {"object": "list", "data": known}

    # ------------------------------------------------------------------ chat
    @app.post("/v1/chat/completions")
    async def chat_completions(request: Request):
        span = Span()
        raw_bytes = await request.body()
        try:
            raw = json.loads(raw_bytes or b"{}")
        except json.JSONDecodeError as exc:
            return JSONResponse(
                {"error": {"message": f"invalid JSON body: {exc}", "type": "invalid_request_error"}},
                status_code=400,
            )

        try:
            parsed = ChatRequest.model_validate(raw)
        except Exception as exc:  # noqa: BLE001
            return JSONResponse(
                {"error": {"message": str(exc), "type": "invalid_request_error"}},
                status_code=422,
            )

        session, how = identify(
            request.headers, raw,
            header_name=cfg.session.header, default=cfg.session.default,
        )
        span.session = session
        span.model = parsed.model
        span.stream = bool(parsed.stream)

        with bind(session=session, req_id=span.req_id, stage="proxy"):
            # 本轮真正要记的用户输入。取「最后一条 user」而不是整个 delta，
            # 理由见 core/turns.py:pick_user_text 的注释。
            writer = request.app.state.writer
            known = _recent_turns(db_path, session, writer=writer)
            user_text = pick_user_text(raw.get("messages") or [], known)
            sink = _TurnSink(db_path, session, user_text, known,
                             cfg.pricing.as_dict(), writer=writer,
                             on_committed=lambda s: _schedule_extract(request.app, s))
            api_key = cfg.resolve_api_key(request.headers.get("authorization"))
            if api_key and app.state.extract_enabled:
                app.state.session_keys[session] = api_key
            if not api_key:
                log.warning("request.no_key", extra={"fields": {"session_from": how}})
                return JSONResponse(
                    {"error": {
                        "message": "Missing upstream API key: set Authorization header, "
                                   "config.yaml upstream.api_key / deepseek.api_key, or "
                                   "OPENAI_API_KEY / DEEPSEEK_API_KEY / HIPPO_API_KEY",
                        "type": "invalid_request_error",
                        "code": "missing_api_key",
                    }},
                    status_code=401,
                )

            payload = dict(raw)  # 原样；只在下面对 stream_options 动手
            if parsed.stream:
                _inject_stream_options(payload, parsed.model)

            # ---- M13 装配：检索 + 裁剪 + 注入 ----
            # 整段包在 try 里：记忆坏了不该让用户连聊天都聊不了。
            # 装不上就当没装（模型照常答，只是不记得事），并且明确记日志。
            try:
                store_pack = Store(writer) if writer is not None else None
                if store_pack is not None and user_text:
                    store_pack.attach_config(cfg)
                    # ---- M27.3 预算熔断：每轮开头看一眼，超了下一轮就降级
                    # 检查失败按"不降级"处理：预算读不出来是统计的毛病，
                    # 不该因此让用户失去记忆能力。
                    degrade = False
                    try:
                        bst = budget_check(store_pack, cfg)
                        degrade = bst.degraded
                        app.state.degraded = degrade
                        if degrade:
                            log.warning("budget.degrade", extra={"fields": {
                                "used": bst.used, "limit": bst.limit,
                                "chat": bst.chat_tokens,
                                "extract": bst.extract_tokens}})
                    except Exception as exc:  # noqa: BLE001
                        log.warning("budget.check.failed",
                                    extra={"fields": {"err": repr(exc)}})
                    pres = pack(store_pack, session, user_text, cfg=cfg,
                                degrade=degrade)
                    if pres.text:
                        payload["messages"] = inject(
                            payload.get("messages") or [], pres.text)
                    span.pack_tokens = pres.total_tokens
                    log.info("pack.done", extra={"fields": {
                        "tokens": pres.total_tokens, "reused": pres.reused,
                        "degraded": pres.degraded,
                        "trigger": pres.trigger.reason if pres.trigger else "",
                        "dropped": len(pres.dropped), "digest": pres.digest}})
            except Exception as exc:  # noqa: BLE001
                log.warning("pack.failed", extra={"fields": {"err": repr(exc)}})

            span.pack_done()
            url = _endpoint(cfg.deepseek.base_url, "/chat/completions")
            headers = _forward_headers(request, api_key)
            client: httpx.AsyncClient = request.app.state.client

            log.info("request.received", extra={"fields": {
                "session_from": how, "stream": span.stream, "turns": len(raw.get("messages") or []),
            }})

            try:
                upstream_req = client.build_request(
                    "POST", url, content=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                    headers=headers,
                )
                upstream = await client.send(upstream_req, stream=bool(parsed.stream))
            except httpx.HTTPError as exc:
                span.finish()
                log.error("upstream.error", extra={"fields": {"err": repr(exc)}})
                _persist(span)
                return JSONResponse(
                    {"error": {"message": f"上游连接失败: {exc}", "type": "upstream_error"}},
                    status_code=502,
                )

            # 上游报错：原样回给客户端，别包装成 200
            if upstream.status_code >= 400:
                body = await upstream.aread()
                await upstream.aclose()
                span.finish()
                log.warning("upstream.status", extra={"fields": {
                    "status": upstream.status_code, "span": span.summary()}})
                _persist(span)
                return Response(
                    content=body,
                    status_code=upstream.status_code,
                    media_type=upstream.headers.get("content-type", "application/json"),
                )

            if not parsed.stream:
                return await _respond_unary(upstream, span, sink)

            return StreamingResponse(
                _relay(upstream, span, sink),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                    "X-Accel-Buffering": "no",  # 没有这行，nginx 会攒满 buffer 才吐
                },
            )

    return app
