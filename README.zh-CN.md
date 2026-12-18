<div align="center">

<img src="docs/assets/hero-banner-zh.svg" alt="hippo-proxy — 零向量数据库单文件 SQLite 记忆代理、原生 MCP Server 与三维交互式记忆图谱" width="100%" />

<br />

[![CI](https://img.shields.io/github/actions/workflow/status/Shoren-Syi/hippo-proxy/ci.yml?branch=main&style=flat-square&label=CI&color=73d6c9)](https://github.com/Shoren-Syi/hippo-proxy/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/hippo-proxy?style=flat-square&color=83aaff&label=PyPI)](https://pypi.org/project/hippo-proxy/)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11+-73d6c9?style=flat-square)](https://www.python.org/downloads/)
[![MCP](https://img.shields.io/badge/MCP-stdio%20JSON--RPC%202.0-b49cff?style=flat-square)](examples/mcp.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-efc683?style=flat-square)](LICENSE)

[English](README.md) · **简体中文**

[为什么选它](#-为什么选择-hippo-proxy) · [60 秒上手](#-60-秒快速上手) · [实测基准](docs/benchmarks-zh.md) · [零向量库架构](docs/architecture-zh.md) · [CLI 与示例](docs/cli-reference-zh.md)

改一行 **`base_url`** 即可接入任意 OpenAI 兼容客户端，或一行 **`hippo mcp`** 直连 **Claude Code / Cursor / Claude Desktop / Codex CLI**。

</div>

---

<div align="center">
  <img src="docs/memory-board.gif" alt="hippo-proxy 实时交互式三维记忆看板" width="100%" />
  <p><sub><code>http://127.0.0.1:8787/board</code> 实机看板（中英双语一键切换），由 <code>hippo serve</code> 直接提供</sub></p>
</div>

<div align="center">
  <img src="docs/assets/metrics-strip-zh.svg" alt="核心实测指标：59 MB 峰值内存、8.88 ms 检索 p50、96.2% Token 节省、0 次 24h 挂机调用" width="100%" />
</div>

---

## 为什么选择 `hippo-proxy`？

对于个人 Agent、编程助手和长对话场景，**确定性 SQLite WAL + FTS5 BM25 在成本、速度与前缀缓存命中率上全面胜出向量库方案**：

| 对比维度 | 向量库 + Embedding 方案 | **`hippo-proxy`（SQLite WAL + FTS5）** |
| :--- | :--- | :--- |
| **运行开销** | Docker + Qdrant/Chroma + 向量模型（数 GB） | **单 SQLite 文件 · 峰值 `59 MB` 内存 · 零显存** |
| **KV 前缀缓存** | 动态拼接打乱前缀，每轮失效 | **保住缓存（约 72% 命中）**，`A→B→C→D→E` 稳定装配 |
| **时间轴事实** | 语义近似导致模糊误召回 | **确定性事实账本**（`0.000` 矛盾率，支持 `--at` 回溯） |
| **遗忘与维护** | 扁平 Top-K 噪声堆积 | **艾宾浩斯遗忘曲线 + 挂机 0 次模型调用** |

## 60 秒快速上手

```bash
pip install hippo-proxy
hippo init
```

### 方式一：原生 MCP Server（Claude Code / Cursor / Codex）

```bash
claude mcp add hippo -- hippo mcp
```

提供 7 个工具（`hippo_remember`、`hippo_recall`、`hippo_set_fact`、`hippo_facts`、`hippo_traits`、`hippo_pin`、`hippo_stats`）与 2 个资源（`hippo://stats`、`hippo://facts/<session>`）。Cursor、Claude Desktop 与 Codex 配置见 [`examples/mcp.md`](examples/mcp.md)。

### 方式二：OpenAI 兼容记忆代理

```bash
hippo serve   # 同时启动 /v1 代理与 /board 三维看板
```

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8787/v1", api_key="sk-...")
resp = client.chat.completions.create(
    model="deepseek-chat",
    messages=[{"role": "user", "content": "我住在杭州，对花生严重过敏。"}],
    extra_headers={"X-Hippo-Session": "main"},
)
```

## 文档导航（`docs/`）

- **[实测基准数据](docs/benchmarks-zh.md)** — LoCoMo（`R@20 = 76.2%`、省 `96.2%` Token）、200 轮长对话（`100%` 召回、省 `83.1%` 成本）与 20 并发压测（`0.0%` 错误）。
- **[架构设计与三维看板](docs/architecture-zh.md)** — `A→B→C→D→E` 装配、三段式混合检索、遗忘曲线与看板截图。
- **[CLI 参考与接入示例](docs/cli-reference-zh.md)** — 完整命令行参数、本地 Ollama 与 SillyTavern 接入指南。
- **[DeepSeek Harness 插件](https://github.com/Shoren-Syi/dsh-plugin-xujie-memory)** — 基于本内核的官方 DSH 侧栏插件。

## 参与贡献与协议

开发与测试见 [`CONTRIBUTING.md`](CONTRIBUTING.md)，版本记录见 [`CHANGELOG.md`](CHANGELOG.md)，安全披露见 [`SECURITY.md`](SECURITY.md)。基于 [MIT](LICENSE) 协议开源。
