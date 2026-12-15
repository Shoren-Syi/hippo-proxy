# Security Policy

## Supported Versions

Security fixes are provided for the latest released `1.x` version of `hippo-proxy`.

| Version | Supported |
| :--- | :---: |
| `1.1.x` | ✅ |
| `< 1.1.0` | ❌ |

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for suspected security vulnerabilities (such as SQL injection, path traversal, proxy header/API-key leakage, or XSS in `/board`).

Instead, report it privately using [GitHub Security Advisories](https://github.com/Shoren-Syi/hippo-proxy/security/advisories/new). Please include:

- A description of the vulnerability and potential impact
- Minimal reproduction steps or proof-of-concept
- Affected version (`hippo --version`) and environment details

## Security Best Practices for Self-Hosting

- `hippo serve` binds to `127.0.0.1` by default — avoid exposing it directly to the public internet without authentication and TLS termination.
- Store upstream API keys in environment variables (`DEEPSEEK_API_KEY`, `OPENAI_API_KEY`, `HIPPO_API_KEY`) rather than committing them to config files.
- Keep `~/.hippo/mem.db` and backup snapshots readable only by your local user account, as they contain conversation memory.
