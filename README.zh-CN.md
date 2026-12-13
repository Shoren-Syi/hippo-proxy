<div align="center">

# hippo-proxy

### 零向量数据库 · 单文件 SQLite 记忆代理 · 原生 MCP Server & 交互式记忆图谱

改一行 **`base_url`** 即可接入 DeepSeek / OpenAI / OpenRouter / Ollama / vLLM / SillyTavern；或一行 **`hippo mcp`** 直连 **Claude Code / Cursor / Claude Desktop / Codex CLI** —— 基于**单文件 SQLite WAL（峰值仅 59 MB 内存）**、**FTS5 BM25 混合检索**、**艾宾浩斯遗忘曲线**、**前缀缓存友好装配**，并内置**中英双语三维交互式记忆看板**。

[![CI](https://github.com/Shoren-Syi/hippo-proxy/actions/workflows/ci.yml/badge.svg)](https://github.com/Shoren-Syi/hippo-proxy/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/hippo-proxy?color=83aaff&label=PyPI)](https://pypi.org/project/hippo-proxy/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-73d6c9.svg)](https://www.python.org/downloads/)
[![MCP](https://img.shields.io/badge/MCP-stdio%20JSON--RPC%202.0-b49cff.svg)](examples/mcp.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-efc683.svg)](LICENSE)

[English](README.md) · **简体中文**

[实测基准数据](#-实测基准数据) · [MCP 接入（Claude Code / Cursor）](#-原生-mcp-serverclaude-code--cursor--codex) · [60 秒代理上手](#-60-秒代理快速上手) · [零向量库架构](#-架构设计为什么不用向量数据库) · [记忆看板](#-交互式记忆看板) · [DSH 适配器](#-deepseek-harness-dsh-官方适配器)

</div>

---

<div align="center">
  <img src="docs/memory-board.gif" alt="hippo-proxy 实时交互式三维记忆看板" width="100%" />
  <p><sub><code>http://127.0.0.1:8787/board</code> 实机录屏 · 中英双语一键切换（<code>EN / 中文</code>）· 三层记忆场（持久记忆 / 重点标注 / 遗忘权重池）+ 外圈存疑星环，由 <code>hippo serve</code> 直接提供</sub></p>
</div>

<details>
<summary>📸 点击查看高清静态截图（全图视角、节点详情抽屉）</summary>

![记忆看板全图](docs/memory-dashboard.png)
![节点详情面板](docs/board-detail.png)

</details>

---

## 📊 实测基准数据

以下数据均由仓库内置脚本（`eval_locomo.py`、`eval_all.py`、`loadtest.py`、`cost_report.py`）实机运行产出，可一行命令复现。

### 1. 公开学术基准 LoCoMo 评测（`eval_locomo.py`）

基于 Snap Research 官方 [`locomo10.json`](https://github.com/snap-research/locomo)（**10 段跨多日长对话、5,882 轮消息、1,536 道可回答 QA**，覆盖单跳、时间推理、多跳、开放域），使用**纯确定性 SQLite WAL + FTS5 BM25 检索**（**零向量库、零 Embedding、零 LLM 调用**，`p50 = 8.88 ms`，`p95 = 15.49 ms`）：

| Top-K | 证据轮召回（Any-Hit） | 全证据命中（All-Hit） | 会话级召回（Session） | 平均召回 Token | 相对全量（33,243 tok）节省 |
| :---: | :---: | :---: | :---: | :---: | :---: |
| **`@5`** | **`60.7%`** | `48.8%` | **`87.0%`** | `319` | **`99.0%`** |
| **`@10`** | **`69.7%`** | `56.6%` | **`92.9%`** | `642` | **`98.1%`** |
| **`@20`** | **`76.2%`** | `62.7%` | **`95.8%`** | `1,270` | **`96.2%`** |

**按 LoCoMo 题型拆解（`Evidence Any-Hit Recall`）：**
- **Temporal 时间推理（`n=321`）**：`R@5 = 65.4%` · `R@10 = 74.8%` · **`R@20 = 81.3%`**
- **Multi-Hop 多跳推理（`n=841`）**：`R@5 = 65.5%` · `R@10 = 73.6%` · **`R@20 = 78.6%`**
- **Single-Hop 单跳事实（`n=282`）**：`R@5 = 49.3%` · `R@10 = 61.7%` · **`R@20 = 72.3%`**
- **Open-Domain 开放域（`n=92`）**：`R@5 = 34.8%` · `R@10 = 41.3%` · **`R@20 = 48.9%`**

> *注：该评测严格衡量零 LLM 调用的检索与压缩层证据可达性，不等同于端到端 LLM-as-a-Judge 问答生成分。*

### 2. 200 轮长对话召回与 Token 效率（`eval_all.py`）

基于 `tests/fixtures/dialog_200.jsonl`（200 轮对话、横跨 8 天虚拟时间轴、50 条事实/事件/计划/偏好测试针）：

| 模式 | 召回率（50 针） | 事实矛盾率 | 每轮平均 Token | 相对全量成本 | 装配 p50 耗时 | 24h 挂机调用 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `none`（仅最近 5 轮 + 人设） | `6.0%` | `0.000` | `549` | `12.4%` (`1.00x`) | `0 ms` | `0` |
| `full`（全量历史重读，8k 上限） | `100.0%` | `0.000` | `4,412` | `100.0%` (`8.04x`) | `2 ms` | `0` |
| **`hippo-proxy`** | **`100.0%`** | **`0.000`** | **`744`** | **`16.9%`（省 83.1%）** | **`3 ms`** | **`0`** |

### 3. 并发压测与内存占用（`loadtest.py`）

真实 `hippo serve` 独立进程，**8,001 条事件（磁盘仅 `4.87 MB` SQLite WAL）**，**20 并发流式客户端 × 100 请求**：

| 指标 | 实测结果 |
| :--- | :--- |
| 数据规模与体积 | **8,001 条事件**，SQLite WAL 文件仅 **`4.87 MB`**（灌库耗时 `0.99 s`） |
| 文件库 `pack()` 耗时（冷路径重检索） | `p50 = 34.31 ms` · `p95 = 56.02 ms` · `p99 = 58.62 ms` |
| 文件库 `pack()` 耗时（热路径复用 D 段） | `p50 = 33.23 ms` · `p95 = 35.82 ms` · `p99 = 49.10 ms` |
| 20 并发流式首包 TTFT（直连 vs 经代理） | 直连 `p50 70 ms / p95 74 ms` → 代理 `p50 186 ms / p95 240 ms / p99 252 ms` |
| 错误率与 SQLite 写锁冲突 | **`0.0%` 错误** · **`0` 次 `database is locked`** |
| 进程峰值常驻内存（`VmHWM`） | **峰值 `59 MB`**（启动 `54 MB`）—— 无需 Qdrant / Chroma / Redis / Embedding 显存 |

### 4. 月度 API 成本核算（`cost_report.py`）

按实测每轮输入 `745` token + 输出 `250` token、`72%` 前缀缓存命中率（DeepSeek 计价 `¥2.0 / ¥0.5 / ¥8.0` 每百万 token，含每 5 轮后台抽取摊销）：

| 使用强度 | 轮次 / 天 | 月总 Token | 预估月成本 |
| :--- | :---: | :---: | :---: |
| **轻度** | 20 | 597,000 | **¥2.13 / 月**（约 $0.30） |
| **中度** | 100 | 2,985,000 | **¥10.64 / 月**（约 $1.48） |
| **重度** | 500 | 14,925,000 | **¥53.19 / 月**（约 $7.40） |

<details>
<summary>本地一键复现四项实测</summary>

```bash
python -m hippo.tools.eval_locomo --download --json /tmp/locomo.json
python -m hippo.tools.eval_all --all --report --idle --json /tmp/eval.json
python -m hippo.tools.loadtest --concurrency 20 --requests 100 --events 8000 --dir /tmp/hippo-load --keep
python -m hippo.tools.cost_report --db /tmp/hippo-load/mem.db --eval-json /tmp/eval.json --completion-tokens 250
```

</details>

---

## 🧩 原生 MCP Server（Claude Code / Cursor / Codex）

`hippo-proxy >= 1.1.0` 内置**零额外依赖的 stdio JSON-RPC 2.0 MCP Server（`hippo mcp`）**，与 `hippo serve` 共享同一份 SQLite WAL 数据库（`~/.hippo/mem.db`）—— 编程 Agent 记下的每一条记忆都可以在 `/board` 三维看板实时查看、钉住和回溯。

```bash
pip install hippo-proxy
hippo init

# Claude Code 一行接入
claude mcp add hippo -- hippo mcp
```

**Cursor（`.cursor/mcp.json`）/ Claude Desktop（`claude_desktop_config.json`）：**

```json
{
  "mcpServers": {
    "hippo": {
      "command": "hippo",
      "args": ["mcp", "--session", "coding"]
    }
  }
}
```

暴露 **7 个工具 + 2 个资源**：`hippo_remember`、`hippo_recall`（支持返回前缀稳定的 `packed_context`）、`hippo_set_fact`、`hippo_facts`（支持 `--at` 历史回溯）、`hippo_traits`、`hippo_pin`、`hippo_stats`、`hippo://stats`、`hippo://facts/<session>`。完整配置见 [`examples/mcp.md`](examples/mcp.md)。

---

## ⚡ 60 秒代理快速上手

### 1. 安装并启动

```bash
pip install hippo-proxy
hippo init
hippo serve
```

单个约 59 MB 的本地进程同时拉起两个服务：
- **OpenAI 兼容记忆代理**：`http://127.0.0.1:8787/v1`
- **中英双语可视化记忆看板**：`http://127.0.0.1:8787/board`

### 2. 任意客户端改一行 `base_url`

**OpenAI Python SDK（兼容 DeepSeek / OpenAI / OpenRouter / vLLM 等）：**

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://127.0.0.1:8787/v1",
    api_key="sk-...",  # 原样透传上游，或设置 DEEPSEEK_API_KEY / OPENAI_API_KEY
)

resp = client.chat.completions.create(
    model="deepseek-chat",
    messages=[{"role": "user", "content": "我住在杭州，对花生严重过敏。"}],
    extra_headers={"X-Hippo-Session": "main"},
)
```

**100% 本地 Ollama（零云端调用）：**

```bash
HIPPO_UPSTREAM__BASE_URL=http://127.0.0.1:11434/v1 \
HIPPO_UPSTREAM__MODEL=qwen2.5:14b \
HIPPO_UPSTREAM__EXTRACT_MODEL=qwen2.5:14b \
HIPPO_UPSTREAM__API_KEY=ollama \
hippo serve
```

**SillyTavern：** API 连接选择 `Custom (OpenAI-compatible)`，Base URL 填 `http://127.0.0.1:8787/v1`。按角色隔离见 [`examples/sillytavern.md`](examples/sillytavern.md)。

---

## 🧠 架构设计：为什么不用向量数据库

对于个人 Agent、编程助手和长对话角色扮演（数千到数万条记忆），引入向量数据库 + Embedding 模型往往带来沉重的内存/显存占用、时间/人名/否定句的模糊误召回，以及每次检索打乱顺序导致大模型 **KV 前缀缓存彻底失效**。

`hippo-proxy` 采用完全确定性、可解释的 **SQLite WAL + FTS5 BM25** 流水线：

- **前缀缓存友好装配（`A → B → C → D → E → 时间锚`）**：人设、人物卡、钉住与事实固定在前，动态检索记忆与分钟级时间锚放在末尾；连续追问走结果级 D 段复用，最大化保住上游前缀缓存。
- **SQLite FTS5 BM25 + 实体/时间融合排序**：L1 先按实体/时间窗收敛候选，L2 融合倒排 `kw_index` 与原生 IDF 加权的 `bm25(events_fts)` 全文打分及艾宾浩斯权重，L3 下钻原文锚点。
- **艾宾浩斯遗忘曲线（`hot` / `warm` / `cold`）**：半衰期按写入重要度 `w0` 分档（3 天 / 30 天 / 180 天），每次真实召回延长半衰期。**遗忘 ≠ 删除**：日常对话过滤低权冷记忆，但显式回忆（"以前 / 之前 / 当时"）可穿透冷层。
- **带时间轴的事实账本**：单值事实（城市、公司等）以 `[valid_from, valid_to)` 演进，当前矛盾率 `0.000`，支持 `hippo facts city --at 2026-03-01` 时光倒流查询。
- **原文锚定与被动纠错**：摘要强绑定对话原文防止滚雪球幻觉；用户口头更正自动触发零 LLM 调用的被动修正。
- **预算熔断与零成本本地心跳**：每日 Token 上限超限时平滑降级为「人设 + 钉住 + 时间锚」不中断聊天；后台权重重算、结构合并、每日 `VACUUM INTO` 快照备份（保留 7 份）全本地运行，挂机 24 小时 **0 次**模型调用。

---

## 🌌 交互式记忆看板

启动 `hippo serve` 后直接浏览器访问 `http://127.0.0.1:8787/board`（支持浏览器语言自动识别与顶栏 **`EN / 中文`** 一键切换）：
- 🔵 **持久记忆**：人物特征卡与当前有效事实。
- 🟡 **重点标注**：用户钉住的记忆（`hippo pin --event <id>`），永不衰减。
- 🟢 **遗忘权重池**：按艾宾浩斯实时权重分层的事件节点。
- ✦ **存疑池（外圈星环）**：待自然澄清的模糊细节，严格限流不盘问用户。
- 内置实时搜索、节点关联钻取、抽取状态监控（`/stats`）、一键热备份（`/backup`）与立即维护（`/maintain`）。

---

## 🔌 DeepSeek Harness (DSH) 官方适配器

如果你使用 **DeepSeek Harness (DSH)**，需要原生侧栏集成、自动内核生命周期管理与内置 Windows x64 Python 运行时，请安装基于本内核的官方 DSH 插件：

👉 **[Shoren-Syi/dsh-plugin-xujie-memory](https://github.com/Shoren-Syi/dsh-plugin-xujie-memory)**

---

## 📄 开源协议

[MIT](LICENSE)
