# Even Realities G2 x Local AI Agent Starter Kit

A portable Python & JSON template kit for connecting **Even Realities G2** (**Custom Agent**, **Terminal Mode / ACP**, and **Even Hub Dashboard Widget**) to a local AI agent with strict token separation and path-restricted Tailscale Funnel security.

![3-Layer Architecture](./docs/even_g2_architecture_en.png)

## Included Files
- `server.py` : OpenAI-compatible adapter (`/v1/chat/completions`, `/v1/models`), persistent session state (`reset session` voice reset & 45s timeout), voice memo CRUD (`/v1/memo`), `.py` script whitelist helper (`allowed_scripts`), and read-only widget endpoint (`/v1/widget`). Enforces `CONNECTION_TOKEN` vs `WIDGET_TOKEN` separation and disables `/docs` & `/openapi.json` (`404`).
- `agy_acp_wrapper.py` : Transparent `stdio` JSON-RPC ACP proxy for `even-terminal`. Enforces `--sandbox` on CLI launch by default (`EVEN_AGENT_SANDBOX=1`), injects `session/set_model` after `session/new` before returning the session response, and auto-approves read-only tool calls (`read,search`) while keeping prompts in English by default (`EVEN_AGENT_JA_PERMISSION=1` enables optional Japanese UI labels).
- `widget_template/` : Even Hub widget templates (`manifest.json`, `layout.json`, `app.json`).
- `config.example.json` : Configuration template (copy to `config.json`).
- `test_starter_kit.py` : Self-contained verification suite (token separation, `/docs` 404, session reset, whitelist, memo CRUD, and mock ACP `--sandbox` + `set_model` proxy).

## Quick Start
```bash
pip install -r requirements.txt
cp config.example.json config.json
python test_starter_kit.py
python server.py
```

## Security Model (Path-Restricted Tailscale Funnel)

![Security Boundary Model](./docs/even_g2_security_boundary_en.png)

Expose **only `/v1/widget`** via Tailscale Funnel while keeping `/v1/chat/completions`, `/v1/memo`, and Terminal Mode (`3600`) restricted to your private Tailscale network (`100.64.0.0/10`):
```bash
tailscale funnel --bg --set-path=/v1/widget http://127.0.0.1:18789/v1/widget
```

## Disclaimer & License
Provided "AS IS" under the MIT License without warranty of any kind. Always verify your Tailscale Funnel path (`tailscale funnel status`) and firewall rules in your own environment before exposing any endpoint.


---

## Custom Local Automation & Windows `.exe` Packaging

Need a custom variation of this tool, or want to turn your own Python script into a safe, non-destructive Windows GUI `.exe` (with Dry-Run mode, automatic backups, and SHA-256 verification)?

- **Scope:** Local-only Python fixes, Dry-Run batch file/CSV tools, and PyInstaller GUI `.exe` packaging (one-time fixed fee, developed with anonymized dummy data only).
- **[Submit a Custom Tool Request (Google Form)](https://forms.gle/yQUyNP86AiFNvx8HA)** *(Form is in Japanese — browser translation & English inquiries welcome; typical reply within 24–48 hours)*
