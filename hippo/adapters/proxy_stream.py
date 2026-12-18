"""OpenAI 代理流式累加、Turn 落盘与异步抽取调度（M2）。"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from ..config import Config
from ..core import turns as turnlog
from ..core.store import Store
from ..core.telemetry import Span, record_metric
from ..core.turns import pick_user_text
from ..log import bind, get_logger

log = get_logger("proxy")

_HOP_BY_HOP = {
    "host", "content-length", "connection", "keep-alive", "transfer-encoding",
    "upgrade", "accept-encoding", "proxy-authorization", "te", "trailer",
}


class ChatRequest(BaseModel):
    """只做校验，不做约束。

    extra="allow" 是必须的：客户端会带几十个字段（logit_bias / seed /
    response_format / 各种私有扩展），漏一个就 422，用户会以为你坏了。
    """

    model_config = ConfigDict(extra="allow")

    model: str = "deepseek-flash"
    messages: list[dict[str, Any]] = Field(default_factory=list)
    stream: bool = False
    user: str | None = None


class StreamAccumulator:
    """从 SSE 分块里拣出 assistant 说的话。

    只认 `delta.content`，不认 `reasoning_content`——
    推理过程是模型的草稿纸，不是它说的话，记进 turns 会污染后续抽取。
    """

    __slots__ = ("parts", "finish_reason", "usage", "done")

    def __init__(self) -> None:
        self.parts: list[str] = []
        self.finish_reason: str | None = None
        self.usage: dict[str, Any] | None = None
        self.done = False

    def feed(self, chunk: dict[str, Any]) -> None:
        choices = chunk.get("choices") or []
        if choices:
            first = choices[0]
            delta = first.get("delta") or {}
            piece = delta.get("content")
            if isinstance(piece, str):
                self.parts.append(piece)
            if first.get("finish_reason"):
                self.finish_reason = first["finish_reason"]
        usage = chunk.get("usage")
        if usage:
            self.usage = usage

    @property
    def text(self) -> str:
        return "".join(self.parts)

    @property
    def complete(self) -> bool:
        """正常收尾才算完整。靠 finish_reason 而不是"有没有收到内容"，
        因为空回复（模型只说了个句号又删掉）也是完整的一轮。"""
        return self.done or self.finish_reason in ("stop", "length", "content_filter")


class _TurnSink:
    """把一轮对话写进 turns，顺带把 metrics 也写掉。

    **一个连接写两件事**。分两次开库要多一次 fsync，实测 5.0ms vs 2.5ms——
    对"客户端关连接前必须结完账"这个场景，这 2.5ms 是实打实的。

    单独拎出来还为了一个原则：**记账失败不能影响聊天**。
    库没初始化、磁盘满、锁等待——统统只记一条 warning。
    """

    def __init__(self, db_path: Path, session: str, user_text: str,
                 known: list, pricing: dict[str, float] | None = None,
                 writer=None, on_committed=None):
        self.writer = writer
        self.db_path = db_path
        self.session = session
        self.user_text = user_text
        self.known = known
        self.pricing = pricing or {}
        self.written = False
        # 结账成功后的钩子（M5.4 用它触发抽取）。
        # 放在这里而不是调用处，是因为结账有两个入口：流式 settle 和非流式
        # _respond_unary。写两遍迟早会漏一个——上一轮"20 轮只落 19 轮"
        # 就是同一类错误。
        self.on_committed = on_committed

    def _is_duplicate(self, assistant_text: str) -> bool:
        """客户端重试会原样重发上一次请求，不能因此多记一轮。

        判定条件是「同一条 user + 同一条 assistant 已经紧挨着存在」。
        只比 content 不比时间，是因为重试通常发生在几秒内；
        隔很久说同一句话（"早"→"早"）不会被误判，因为中间隔着别的轮次。
        """
        if not self.user_text.strip():
            return False
        for i in range(len(self.known) - 1, -1, -1):
            t = self.known[i]
            if t.role != "user":
                continue
            if t.content.strip() != self.user_text.strip():
                return False
            following = [x for x in self.known[i + 1:] if x.role == "assistant"]
            if not following:
                return False
            return following[-1].content.strip() == assistant_text.strip()
        return False

    def commit(self, assistant_text: str, *, partial: bool = False, span=None) -> None:
        if self.written:
            return
        self.written = True

        items = turnlog.build_items(self.user_text, assistant_text, partial=partial)
        if items and not partial and self._is_duplicate(assistant_text):
            log.info("turn.skipped.duplicate", extra={"fields": {
                "session": self.session, "len": len(self.user_text)}})
            items = []

        try:
            if self.writer is not None:
                store = Store(self.writer)
                idxs = store.add_turns(self.session, items) if items else []
                if span is not None:
                    store.add_metric(**span.as_row(pricing=self.pricing))
            else:
                # 库没初始化时退化到短连接，失败会被下面捕获
                with Store.open(self.db_path) as store:
                    idxs = store.add_turns(self.session, items) if items else []
                    if span is not None:
                        store.add_metric(**span.as_row(pricing=self.pricing))
            if idxs:
                log.info("turn.written", extra={"fields": {
                    "idxs": idxs, "partial": partial,
                    "u_len": len(self.user_text), "a_len": len(assistant_text)}})
                if self.on_committed is not None:
                    # 钩子自己吞异常：抽取排期失败不该让"记对话"失败，
                    # 更不该让用户看到 500。
                    try:
                        self.on_committed(self.session)
                    except Exception as exc:  # noqa: BLE001
                        log.warning("extract.schedule.failed", extra={"fields": {
                            "session": self.session, "err": repr(exc)}})
        except Exception as exc:  # noqa: BLE001
            log.warning("turn.write.failed", extra={"fields": {
                "session": self.session, "err": str(exc)}})


def _recent_turns(db_path: Path, session: str, limit: int = 40, writer=None):
    try:
        if writer is not None:
            return Store(writer).get_turns(session, limit)
        with Store.open(db_path) as store:
            return store.get_turns(session, limit)
    except Exception:  # noqa: BLE001
        return []


def _endpoint(base_url: str, path: str) -> str:
    base = base_url.rstrip("/")
    if not base.endswith("/v1"):
        base += "/v1"
    return base + path


def _inject_stream_options(payload: dict[str, Any], model: str) -> dict[str, Any]:
    """流式必须带 include_usage，否则 usage 永远是 0。

    reasoner 跳过：它的参数集和 chat 不一样，多塞一个字段有 400 的风险，
    而这个风险的收益只是"推理模型也统计成本"——不值。
    """
    if "reasoner" in model.lower():
        return payload
    opts = payload.get("stream_options")
    if isinstance(opts, dict):
        if opts.get("include_usage") is not True:
            payload["stream_options"] = {**opts, "include_usage": True}
    else:
        payload["stream_options"] = {"include_usage": True}
    return payload


def _forward_headers(request: Request, api_key: str) -> dict[str, str]:
    headers = {
        "authorization": f"Bearer {api_key}",
        "content-type": "application/json",
    }
    for k, v in request.headers.items():
        lk = k.lower()
        if lk in _HOP_BY_HOP or lk == "authorization":
            continue
        # 只带 x- 自定义头（业务透传），其余交给 httpx 自己生成
        if lk.startswith("x-") and lk not in ("x-hippo-session",):
            headers[lk] = v
    return headers


async def _respond_unary(upstream: httpx.Response, span: Span, sink) -> Response:
    try:
        body = await upstream.aread()
    finally:
        await upstream.aclose()

    span.first_byte()
    data = None
    try:
        data = json.loads(body)
        span.absorb_usage(data.get("usage"))
    except (ValueError, AttributeError):
        data = None

    assistant = ""
    if isinstance(data, dict):
        choices = data.get("choices") or []
        if choices and isinstance(choices[0], dict):
            message = choices[0].get("message") or {}
            if isinstance(message.get("content"), str):
                assistant = message["content"]

    span.finish()
    sink.commit(assistant, span=span)

    log.info("response.done", extra={"fields": span.summary()})
    return Response(
        content=body,
        status_code=upstream.status_code,
        media_type=upstream.headers.get("content-type", "application/json"),
    )


async def _relay(upstream: httpx.Response, span: Span, sink):
    """SSE 逐行透传。

    几个必须做对的点：
      - 空行要重新补上：aiter_lines 会把 SSE 的空行吃掉，不补客户端会黏成一行
      - usage 在最后一块（choices 为 []），必须解析出来
      - 客户端断开时 aclose，否则上游连接会挂到超时
      - **转发的同时累积 assistant 文本**，否则 turns 里只有用户说的话，
        记忆就变成了"用户日记"而不是"对话"
    """
    acc = StreamAccumulator()
    settled = {"done": False}

    def settle(partial: bool) -> None:
        """结账，只结一次。

        必须在收到 `[DONE]` 的**当场**调用，不能只写在 finally 里。
        踩过的坑：客户端读到 `[DONE]` 就立刻关连接，Starlette 取消生成器，
        finally 里的落库可能整个不执行 —— 表现为"聊了 20 轮，库里只有 19 轮"。
        单元测试发现不了，因为测试会把流读完再断言。
        """
        if settled["done"]:
            return
        settled["done"] = True
        span.finish()
        sink.commit(acc.text, partial=partial, span=span)
        log.info("stream.done", extra={"fields": span.summary()})

    try:
        async for line in upstream.aiter_lines():
            if not line:
                continue
            span.first_byte()
            if line.startswith("data:"):
                data = line[5:].strip()
                if data == "[DONE]":
                    acc.done = True
                    settle(False)
                elif data:
                    try:
                        chunk = json.loads(data)
                    except ValueError:
                        chunk = None
                    if isinstance(chunk, dict):
                        acc.feed(chunk)
                        if chunk.get("usage"):
                            span.absorb_usage(chunk["usage"])
            yield (line + "\n\n").encode("utf-8")
    except asyncio.CancelledError:
        log.info("stream.cancelled", extra={"fields": {"req_id": span.req_id}})
        raise
    finally:
        await upstream.aclose()
        # 断开或上游报错时 acc.complete 为 False → 半截内容标 partial
        settle(not acc.complete)


# ---------------------------------------------------------------- M5.4 抽取排期
def _schedule_extract(app: FastAPI, session: str) -> None:
    """结账后决定要不要排一次抽取。**同步、极快、绝不 await**。

    这个函数在"用户已经收到最后一个字之后"执行，理论上可以随便花时间，
    但它跑在请求协程里——一旦 await，客户端关连接的行为就会受影响。
    所以这里只做一次 count 查询（微秒级），然后把活扔给后台任务。

    三道闸：
      1. 抽取总开关（配置关掉 / 库不存在）
      2. 攒够轮数（every_n_turns × 2 条 turn）
      3. 这个 session 已经在抽了（避免一次对话排 5 个任务，5 次调用打同一个窗口）

    M27.3 加了第四道：预算降级中不抽。抽取是**后台的第二笔钱**
    （每 5 轮一次全窗口调用），对话还在花钱时继续抽等于一边漏水一边加水。
    攒着的 turn 不会丢——预算恢复后 pending 还在，下一轮会一次抽完。
    """
    if not getattr(app.state, "extract_enabled", False):
        return
    if getattr(app.state, "degraded", False):
        log.info("extract.skip.budget", extra={"fields": {"session": session}})
        return
    cfg: Config = app.state.cfg
    try:
        store = Store(app.state.writer)
        pending = store.pending_turn_count(session)
    except Exception as exc:  # noqa: BLE001
        log.warning("extract.count.failed", extra={"fields": {"err": repr(exc)}})
        return

    if pending < cfg.extract.every_n_turns * 2:
        return
    if session in app.state.extract_running:
        return

    app.state.extract_running.add(session)
    from . import proxy as _proxy_mod
    task = _proxy_mod.asyncio.create_task(_extract_job(app, session))
    app.state.extract_tasks.add(task)

    def _done(t: asyncio.Task) -> None:
        app.state.extract_tasks.discard(t)
        app.state.extract_running.discard(session)
        exc = t.exception() if not t.cancelled() else None
        if exc is not None:
            log.warning("extract.job.failed", extra={"fields": {
                "session": session, "err": repr(exc)}})

    task.add_done_callback(_done)


async def _extract_job(app: FastAPI, session: str) -> None:
    """后台抽取。所有异常都在这里吃掉——它没有调用方能接住。"""
    from ..core.encode import Encoder
    from ..core.extractor import Extractor

    cfg: Config = app.state.cfg
    key = app.state.session_keys.get(session) or cfg.resolve_api_key(None)
    if not key:
        log.info("extract.skip.no_key", extra={"fields": {"session": session}})
        return

    try:
        store = Store(app.state.writer)
        encoder = Encoder(cfg, app.state.client, key)
        ex = Extractor(store, cfg, encoder)
        rep = await ex.run(session)
        if rep.results:
            log.info("extract.session.done", extra={"fields": {
                "session": session, "windows": len(rep.results),
                "counts": rep.counts(), "events": rep.events, "cost": rep.cost}})
    except Exception as exc:  # noqa: BLE001
        log.error("extract.job.error", extra={"fields": {
            "session": session, "err": repr(exc)}})
