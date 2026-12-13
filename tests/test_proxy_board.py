# -*- coding: utf-8 -*-
"""Verify standalone proxy mounts visual board routes and supports generic upstream config."""
from __future__ import annotations

from hippo.adapters.proxy import create_app
from hippo.config import Config, load_config
from tests.conftest import serve


async def test_proxy_mounts_board_and_maintenance_routes(cfg, db_path, store):
    store.add_event(
        session="demo",
        raw="I live in Singapore and prefer pour-over coffee.",
        summary="User lives in Singapore and likes pour-over coffee",
        keywords="Singapore coffee pour-over",
        pinned=1,
        w0=0.9,
    )
    app = create_app(cfg, store_path=db_path)
    async with serve(app) as client:
        root = await client.get("/", follow_redirects=False)
        assert root.status_code in (302, 307)
        assert root.headers["location"] == "/board"

        page = await client.get("/board")
        assert page.status_code == 200
        assert "HIPPOCAMPUS" in page.text or "memory" in page.text.lower()

        data = await client.get("/board/data")
        assert data.status_code == 200
        body = data.json()
        assert body["ok"] is True
        assert body["counts"]["events"] >= 1

        st = await client.get("/stats")
        assert st.status_code == 200
        assert st.json()["ok"] is True

        bk = await client.post("/backup")
        assert bk.status_code == 200
        assert bk.json()["ok"] is True

        bks = await client.get("/backups")
        assert bks.status_code == 200
        assert len(bks.json()["items"]) >= 1

        mt = await client.post("/maintain")
        assert mt.status_code == 200
        assert mt.json()["ok"] is True


def test_upstream_alias_and_generic_env_keys(tmp_path, monkeypatch):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "upstream:\n"
        "  base_url: http://127.0.0.1:11434/v1\n"
        "  model: qwen2.5:14b\n"
        "  extract_model: qwen2.5:7b\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-test")
    cfg = load_config(cfg_file)
    assert cfg.deepseek.base_url == "http://127.0.0.1:11434/v1"
    assert cfg.deepseek.model == "qwen2.5:14b"
    assert cfg.resolve_api_key(None) == "sk-openai-test"
    assert cfg.resolve_api_key("Bearer sk-header") == "sk-header"
