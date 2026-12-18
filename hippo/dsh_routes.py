"""DSH 内核公共类型、父进程看门狗、看板与 QQ 桥接路由（M29）。"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import Any, Callable, Literal

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field

from . import __version__
from .config import Config
from .core.store import Store
from .log import get_logger

log = get_logger("dsh_kernel")

_BOARD_HTML = Path(__file__).resolve().parent / "data" / "board.html"


class EventBody(BaseModel):
    # 空会话名会造出一条"没有归属"的记忆：面板里显示空白、按会话检索也找不到。
    # 长度上限防止有人把整段文本当会话名塞进来。
    session: str = Field(min_length=1, max_length=200)
    # 只收这两种：其它角色（system/tool/随便乱传）进来只会污染记忆，
    # 而且它们本来就不是"人说过的内容"。
    role: Literal["user", "assistant"] = "user"
    text: str


class AssembleBody(BaseModel):
    session: str
    text: str = ""


def _open_store(db: Path, cfg: Config) -> Store:
    return Store.open(db, cfg)


def _watch_parent(parent_pid: int) -> None:
    """父进程退出时结束内核；Windows 不能用 os.kill(pid, 0) 探测。"""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel32.OpenProcess(0x00100000, False, parent_pid)  # SYNCHRONIZE
        if not handle:
            if ctypes.get_last_error() == 87:  # 进程不存在
                os._exit(0)
            log.warning("kernel.parent.watch_failed")
            return
        try:
            result = kernel32.WaitForSingleObject(handle, 0xFFFFFFFF)
        finally:
            kernel32.CloseHandle(handle)
        if result == 0:  # WAIT_OBJECT_0
            os._exit(0)
        log.warning("kernel.parent.watch_failed")
        return

    import time
    while True:
        try:
            os.kill(parent_pid, 0)
        except ProcessLookupError:
            os._exit(0)
        except PermissionError:
            pass
        time.sleep(5)


def register_board_routes(
    app: FastAPI,
    store_fn: Callable[[], Store],
    cfg: Config,
    *,
    db: Path,
    api_key: str,
    instance_id: str,
    maintenance_fn: Callable[..., dict],
) -> None:
    @app.get("/health")
    def health() -> dict:
        return {"ok": True, "version": __version__, "db": str(db), "extract": bool(api_key), "instance": instance_id}

    # ------------------------------------------------------------ 记忆看板（M30）
    @app.get("/board/data")
    def board_data() -> dict:
        store = store_fn()
        try:
            snap = store.board_snapshot()
            snap["db"] = str(db)
            return {"ok": True, "extraction_configured": bool(api_key), **snap}
        except Exception as exc:  # noqa: BLE001
            log.warning("kernel.board.failed", extra={"fields": {"err": repr(exc)}})
            return {"ok": False, "error": repr(exc)}
        finally:
            store.close()

    @app.get("/board", response_class=HTMLResponse)
    def board_page() -> str:
        try:
            return _BOARD_HTML.read_text(encoding="utf-8")
        except OSError:
            return "<h1>board.html 缺失</h1>"

    @app.post("/backup")
    async def make_backup() -> dict:
        """手动备份一份（面板按钮用）。"""
        from .core import backup as backup_mod
        try:
            target = backup_mod.backup(db, keep=int(cfg.backup.keep))
            files = backup_mod.list_backups(target.parent)
            return {"ok": True, "path": str(target), "name": target.name,
                    "size": target.stat().st_size, "count": len(files)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": repr(exc)[:200]}

    @app.get("/backups")
    def list_backups_route() -> dict:
        from .core import backup as backup_mod
        try:
            items = [
                {"name": p.name, "size": p.stat().st_size,
                 "mtime": int(p.stat().st_mtime)}
                for p in backup_mod.list_backups(backup_mod.backups_dir_for(db))
            ]
            items.sort(key=lambda x: x["mtime"], reverse=True)
            return {"ok": True, "items": items, "dir": str(backup_mod.backups_dir_for(db))}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": repr(exc)[:200]}

    @app.post("/restore")
    async def restore_backup(name: str) -> dict:
        """用指定备份覆盖当前库。

        运行中恢复有风险：restore() 会把旧库改名留作 `.pre-restore-*.bak`，
        之后新的连接读到的是恢复后的库。恢复完成后建议重启 DSH。
        """
        from .core import backup as backup_mod
        try:
            path = backup_mod.backups_dir_for(db) / name
            if not path.exists():
                return {"ok": False, "error": "备份不存在"}
            if app.state.extract_tasks:
                return {"ok": False, "error": "还有抽取任务在跑，稍后再试"}
            target = backup_mod.restore(db, path)
            return {"ok": True, "db": str(target), "hint": "建议重启 DSH 让所有连接重新打开"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": repr(exc)[:200]}

    @app.post("/maintain")
    async def maintain(force: bool = True) -> dict:
        """手动触发维护（面板"立即维护"按钮用）。"""
        return await asyncio.to_thread(maintenance_fn, force=force)

    @app.get("/stats")
    def stats() -> dict:
        """面板"状态"页用：抽取实况 + 队列 + 最近一次结果。"""
        store = store_fn()
        try:
            data = store.stats_summary()
        finally:
            store.close()
        data.update({
            "ok": True,
            "version": __version__,
            "db": str(db),
            "extract_configured": bool(api_key),
            "digest_enabled": bool(getattr(cfg.digest, "enabled", True)),
            "extract_model": str(getattr(cfg.deepseek, "extract_model", "")),
            "retry_empty": bool(getattr(cfg.extract, "retry_empty", False)),
        })
        return data

    @app.get("/favicon.ico")
    def favicon() -> Response:
        # 看板页面没有图标，浏览器会请求 favicon；给 204 消掉控制台 404。
        return Response(status_code=204)


def register_qq_routes(app: FastAPI, store_fn: Callable[[], Store]) -> None:
    async def _qq_body(request: Request) -> dict:
        try:
            data = await request.json()
        except Exception:  # noqa: BLE001
            raise ValueError("请求体必须是 JSON")
        if not isinstance(data, dict):
            raise ValueError("请求体必须是对象")
        return data

    @app.get("/qq/settings/active")
    def qq_settings_active() -> dict:
        from dataclasses import asdict as _asdict

        from .core import qq
        store = store_fn()
        try:
            settings = qq.active_settings(store.conn)
            return {"ok": True, "settings": _asdict(settings) if settings else None}
        finally:
            store.close()

    @app.post("/qq/settings")
    async def qq_settings_set(request: Request) -> Response:
        from .core import qq
        try:
            data = await _qq_body(request)
        except ValueError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
        store = store_fn()
        try:
            settings = qq.set_settings(store.conn, data, now=int(time.time()))
            return JSONResponse({"ok": True, "revision": settings.revision})
        except ValueError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
        finally:
            store.close()

    @app.delete("/qq/settings")
    def qq_settings_clear() -> dict:
        from .core import qq
        store = store_fn()
        try:
            qq.clear_settings(store.conn)
            return {"ok": True}
        finally:
            store.close()

    @app.post("/qq/budget/configure")
    async def qq_budget_configure(request: Request) -> Response:
        from .core import qq
        try:
            data = await _qq_body(request)
            policy = qq.BudgetPolicy(
                per_request=int(data["per_request"]), daily=int(data["daily"]),
                monthly=int(data["monthly"]), input_price=int(data["input_price"]),
                output_price=int(data["output_price"]), daily_calls=int(data["daily_calls"]),
                cache_price=None if data.get("cache_price") is None else int(data["cache_price"]),
            )
            store = store_fn()
            try:
                qq.configure_budget(store.conn, str(data.get("scope_id") or ""), policy,
                                    data.get("activity_limits") or {})
            finally:
                store.close()
            return JSONResponse({"ok": True})
        except (KeyError, TypeError, ValueError) as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    @app.post("/qq/budget/reserve")
    async def qq_budget_reserve(request: Request) -> Response:
        from .core import qq
        try:
            data = await _qq_body(request)
            store = store_fn()
            try:
                call_id = qq.reserve(store.conn, str(data.get("scope_id") or ""),
                                     str(data.get("activity") or ""),
                                     int(data["input_limit"]), int(data["output_limit"]))
            finally:
                store.close()
            return JSONResponse({"ok": True, "call_id": call_id})
        except qq.BudgetDenied as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=429)
        except (KeyError, TypeError, ValueError) as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    @app.post("/qq/budget/settle")
    async def qq_budget_settle(request: Request) -> Response:
        from .core import qq
        try:
            data = await _qq_body(request)
            store = store_fn()
            try:
                amount = qq.settle(store.conn, str(data.get("call_id") or ""),
                                   int(data["input_tokens"]), int(data["output_tokens"]),
                                   int(data.get("cached_tokens") or 0))
            finally:
                store.close()
            return JSONResponse({"ok": True, "amount": amount})
        except (KeyError, TypeError, ValueError) as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    @app.get("/qq/budget/status")
    def qq_budget_status(scope: str = "") -> Response:
        from .core import qq
        if not scope:
            return JSONResponse({"ok": False, "error": "缺少 scope"}, status_code=400)
        store = store_fn()
        try:
            return JSONResponse({"ok": True, **qq.budget_status(store.conn, scope)})
        except qq.BudgetDenied as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)
        finally:
            store.close()
