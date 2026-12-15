# Contributing to `hippo-proxy`

Thanks for your interest in contributing to **hippo-proxy**! Whether it's a bug fix, retrieval/ranking improvement, MCP integration, visual board polish, benchmark, or documentation update, contributions are warmly welcomed.

## Development Setup

Requirements: **Python 3.11+** with SQLite FTS5 enabled (included in standard Python builds).

```bash
git clone https://github.com/Shoren-Syi/hippo-proxy.git
cd hippo-proxy
python -m pip install -e ".[dev]"
```

Verify your environment:

```bash
hippo --version
hippo init --dir /tmp/hippo-dev
hippo doctor --dir /tmp/hippo-dev
```

## Running Tests & Benchmarks

Run the fast test suite (same command used in CI):

```bash
python -m pytest -q --tb=short -m "not slow"
```

Run the full suite including slow stress/scale tests:

```bash
python -m pytest -q
```

Verify package build & README metadata before opening a PR:

```bash
python -m build
python -m twine check dist/*
```

Reproduce key benchmarks when touching retrieval, packing, or storage:

```bash
python -m hippo.tools.eval_all --all --report --idle
python -m hippo.tools.eval_locomo --download
```

## Design Principles

When proposing changes, please keep `hippo-proxy`'s core invariants in mind:

1. **Zero Vector DB / Lightweight Runtime** — keep memory footprint tiny and avoid heavy runtime dependencies.
2. **Prefix-Cache Stability** — preserve deterministic `A → B → C → D → E → Anchor` ordering so upstream KV caches stay warm.
3. **Deterministic & Inspectable** — every recalled memory or fact should remain traceable to verbatim source turns (`raw`) and visible in `/board`.
4. **Timezone-Safe & Cross-Platform** — tests must pass cleanly in UTC and arbitrary IANA timezones across Linux, macOS, and Windows.
5. **Bilingual Parity** — keep `README.md` / `README.zh-CN.md` and `/board` `EN / 中文` strings aligned for user-facing features.

## Pull Request Guidelines

- Keep PRs focused and include targeted tests under `tests/`.
- Never commit personal `.db` files, cassettes with live API keys, or secrets.
- Reference related issues (e.g., `Fixes #123`) in your PR description.
