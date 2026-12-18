# Measured Benchmarks

All numbers below are measured directly from reproducible scripts in `hippo/tools/` (`eval_locomo.py`, `eval_all.py`, `loadtest.py`, `cost_report.py`).

## 1. Official LoCoMo Public Benchmark (`eval_locomo.py`)

Evaluated on Snap Research's [`locomo10.json`](https://github.com/snap-research/locomo) (**10 long multi-session conversations · 5,882 turns · 1,536 answerable QAs**) using **pure deterministic SQLite WAL + FTS5 BM25 retrieval** (**zero vector DB, zero embeddings, zero LLM calls**, `p50 = 8.88 ms`, `p95 = 15.49 ms`):

| Top-K | Evidence Recall (Any-Hit) | Evidence Recall (All-Hit) | Session Recall | Avg Retrieved Tokens | Token Savings vs Full (`33,243` tok) |
| :---: | :---: | :---: | :---: | :---: | :---: |
| **`@5`** | **`60.7%`** | `48.8%` | **`87.0%`** | `319` | **`99.0%`** |
| **`@10`** | **`69.7%`** | `56.6%` | **`92.9%`** | `642` | **`98.1%`** |
| **`@20`** | **`76.2%`** | `62.7%` | **`95.8%`** | `1,270` | **`96.2%`** |

### Breakdown by QA Category

- **Temporal (`n=321`)**: `R@5 = 65.4%` · `R@10 = 74.8%` · **`R@20 = 81.3%`**
- **Multi-Hop (`n=841`)**: `R@5 = 65.5%` · `R@10 = 73.6%` · **`R@20 = 78.6%`**
- **Single-Hop (`n=282`)**: `R@5 = 49.3%` · `R@10 = 61.7%` · **`R@20 = 72.3%`**
- **Open-Domain (`n=92`)**: `R@5 = 34.8%` · `R@10 = 41.3%` · **`R@20 = 48.9%`**

> *Note: This transparently evaluates the deterministic retrieval & compression layer (ground-truth evidence reachability upper bound, zero LLM calls), not end-to-end LLM-as-a-Judge QA generation accuracy.*

## 2. 200-Turn Long-Context Recall & Token Efficiency (`eval_all.py`)

Evaluated on `tests/fixtures/dialog_200.jsonl` (200 turns, 50 planted facts/events/plans/preferences across 8 simulated days):

| Mode | Recall (50 Needles) | Contradiction Rate | Avg Tokens / Turn | Token Cost vs Full | Pack p50 Latency | 24h Idle LLM Calls |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `none` (last 5 turns + persona) | `6.0%` | `0.000` | `549` | `12.4%` (`1.00x`) | `0 ms` | `0` |
| `full` (full history replay, 8k cap) | `100.0%` | `0.000` | `4,412` | `100.0%` (`8.04x`) | `2 ms` | `0` |
| **`hippo-proxy`** | **`100.0%`** | **`0.000`** | **`744`** | **`16.9%` (-83.1%)** | **`3 ms`** | **`0`** |

## 3. Concurrency, Scale & Monthly Cost (`loadtest.py` & `cost_report.py`)

Measured on a real `hippo serve` process backed by an **8,001-event SQLite WAL database (`4.87 MB` on disk)** under **20 concurrent streaming clients × 100 requests**, plus monthly DeepSeek API cost projection (`745` in / `250` out tokens, `72%` prefix-cache hit rate, amortized background extraction every 5 turns):

| Metric | Measured Result |
| :--- | :--- |
| Dataset & DB footprint | **8,001 events** in **`4.87 MB`** SQLite WAL (seeded in `0.99 s`) |
| On-disk `pack()` latency | Cold `p50 34.31 ms / p95 56.02 ms` · Warm D-block reuse `p50 33.23 ms / p95 35.82 ms` |
| 20-concurrency streaming TTFT | Direct `p50 70 ms / p95 74 ms` → Proxy `p50 186 ms / p95 240 ms / p99 252 ms` |
| Stability & lock contention | **`0.0%` errors** · **`0` `database is locked`** |
| Peak process memory (`VmHWM`) | **`59 MB` peak** (`54 MB` at boot) — zero Qdrant, Chroma, Redis, or GPU |
| Est. monthly API cost | **Light** (20/day): **¥2.13 (~$0.30)** · **Medium** (100/day): **¥10.64 (~$1.48)** · **Heavy** (500/day): **¥53.19 (~$7.40)** |

## Reproduce Locally

```bash
python -m hippo.tools.eval_locomo --download --json /tmp/locomo.json
python -m hippo.tools.eval_all --all --report --idle --json /tmp/eval.json
python -m hippo.tools.loadtest --concurrency 20 --requests 100 --events 8000 --dir /tmp/hippo-load --keep
python -m hippo.tools.cost_report --db /tmp/hippo-load/mem.db --eval-json /tmp/eval.json --completion-tokens 250
```
