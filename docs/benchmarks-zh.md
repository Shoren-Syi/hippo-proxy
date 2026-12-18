# 实测基准数据

以下数据均由 `hippo/tools/` 内置脚本（`eval_locomo.py`、`eval_all.py`、`loadtest.py`、`cost_report.py`）实机运行产出，可一键复现。

## 1. 公开学术基准 LoCoMo 评测（`eval_locomo.py`）

基于 Snap Research 官方 [`locomo10.json`](https://github.com/snap-research/locomo)（**10 段跨多日长对话 · 5,882 轮消息 · 1,536 道可回答 QA**），使用**纯确定性 SQLite WAL + FTS5 BM25 检索**（**零向量库、零 Embedding、零 LLM 调用**，`p50 = 8.88 ms`，`p95 = 15.49 ms`）：

| Top-K | 证据轮召回（Any-Hit） | 全证据命中（All-Hit） | 会话级召回（Session） | 平均召回 Token | 相对全量（`33,243` tok）节省 |
| :---: | :---: | :---: | :---: | :---: | :---: |
| **`@5`** | **`60.7%`** | `48.8%` | **`87.0%`** | `319` | **`99.0%`** |
| **`@10`** | **`69.7%`** | `56.6%` | **`92.9%`** | `642` | **`98.1%`** |
| **`@20`** | **`76.2%`** | `62.7%` | **`95.8%`** | `1,270` | **`96.2%`** |

### 按 LoCoMo 题型拆解

- **Temporal 时间推理（`n=321`）**：`R@5 = 65.4%` · `R@10 = 74.8%` · **`R@20 = 81.3%`**
- **Multi-Hop 多跳推理（`n=841`）**：`R@5 = 65.5%` · `R@10 = 73.6%` · **`R@20 = 78.6%`**
- **Single-Hop 单跳事实（`n=282`）**：`R@5 = 49.3%` · `R@10 = 61.7%` · **`R@20 = 72.3%`**
- **Open-Domain 开放域（`n=92`）**：`R@5 = 34.8%` · `R@10 = 41.3%` · **`R@20 = 48.9%`**

> *注：该评测严格衡量零 LLM 调用的检索与压缩层证据可达性上限，不等同于端到端 LLM-as-a-Judge 问答生成分。*

## 2. 200 轮长对话召回与 Token 效率（`eval_all.py`）

基于 `tests/fixtures/dialog_200.jsonl`（200 轮对话、横跨 8 天虚拟时间轴、50 条事实/事件/计划/偏好测试针）：

| 模式 | 召回率（50 针） | 事实矛盾率 | 每轮平均 Token | 相对全量成本 | 装配 p50 耗时 | 24h 挂机调用 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `none`（仅最近 5 轮 + 人设） | `6.0%` | `0.000` | `549` | `12.4%` (`1.00x`) | `0 ms` | `0` |
| `full`（全量历史重读，8k 上限） | `100.0%` | `0.000` | `4,412` | `100.0%` (`8.04x`) | `2 ms` | `0` |
| **`hippo-proxy`** | **`100.0%`** | **`0.000`** | **`744`** | **`16.9%`（省 83.1%）** | **`3 ms`** | **`0`** |

## 3. 并发压测与月度成本核算（`loadtest.py` & `cost_report.py`）

真实 `hippo serve` 独立进程，**8,001 条事件（磁盘仅 `4.87 MB` SQLite WAL）**，**20 并发流式客户端 × 100 请求**，并结合实测每轮 `745` 输入 / `250` 输出 token 与 `72%` 前缀缓存命中率（DeepSeek 计价，含每 5 轮后台抽取摊销）：

| 指标 | 实测结果 |
| :--- | :--- |
| 数据规模与磁盘体积 | **8,001 条事件**，SQLite WAL 文件仅 **`4.87 MB`**（灌库耗时 `0.99 s`） |
| 文件库 `pack()` 耗时 | 冷路径 `p50 34.31 ms / p95 56.02 ms` · 热路径复用 D 段 `p50 33.23 ms / p95 35.82 ms` |
| 20 并发流式首包 TTFT | 直连 `p50 70 ms / p95 74 ms` → 经代理 `p50 186 ms / p95 240 ms / p99 252 ms` |
| 稳定性与锁冲突 | **`0.0%` 错误率** · **`0` 次 `database is locked`** |
| 进程峰值常驻内存（`VmHWM`） | **峰值 `59 MB`**（启动 `54 MB`）—— 无需 Qdrant / Chroma / Redis / 显存 |
| 预估月度 API 成本 | **轻度**（20 轮/天）：**¥2.13** · **中度**（100 轮/天）：**¥10.64** · **重度**（500 轮/天）：**¥53.19** |

## 本地一键复现

```bash
python -m hippo.tools.eval_locomo --download --json /tmp/locomo.json
python -m hippo.tools.eval_all --all --report --idle --json /tmp/eval.json
python -m hippo.tools.loadtest --concurrency 20 --requests 100 --events 8000 --dir /tmp/hippo-load --keep
python -m hippo.tools.cost_report --db /tmp/hippo-load/mem.db --eval-json /tmp/eval.json --completion-tokens 250
```
