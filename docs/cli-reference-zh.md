# CLI 参考与示例

```bash
hippo init                           # 初始化 ~/.hippo/config.yaml、persona.md 与 mem.db
hippo doctor                         # 自检 Python >=3.11、SQLite FTS5、配置、词典与提示词
hippo serve --port 8787              # 启动 OpenAI 兼容代理（/v1）+ 可视化看板（/board）
hippo mcp [--session main]           # 启动零依赖 stdio MCP Server（Claude Code / Cursor / Codex）
hippo remember "对花生严重过敏" --pin
hippo recall "我对什么过敏" --raw --explain
hippo facts [key] [--at 2026-03-01]  # 查看当前或历史某时间点的事实状态
hippo traits [--entity Alex]         # 查看带证据锚点的人物特征卡
hippo pin --list                     # 管理重点标注（永不衰减）记忆
hippo stats --budget --disk --heartbeat
hippo backup / hippo restore --latest
hippo consolidate --no-summary       # 本地结构去重合并（0 次模型调用）
hippo recompute [--explain <id>]     # 查看或重算艾宾浩斯衰减权重
```

## 接入示例

| 示例文件 | 说明 |
| :--- | :--- |
| [`examples/mcp.md`](../examples/mcp.md) | Claude Code / Cursor / Claude Desktop / Codex CLI 完整接入配置与工具说明 |
| [`examples/openai_sdk.py`](../examples/openai_sdk.py) | OpenAI Python SDK 多轮对话与 `X-Hippo-Session` 隔离示例 |
| [`examples/ollama_local.py`](../examples/ollama_local.py) | 100% 本地 Ollama 私有记忆闭环示例 |
| [`examples/sillytavern.md`](../examples/sillytavern.md) | SillyTavern 连接配置与按角色会话隔离指南 |
| [`examples/curl.sh`](../examples/curl.sh) | 最简 `curl` 接口连通性验证脚本 |
