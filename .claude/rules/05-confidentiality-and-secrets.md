# Confidentiality, Secrets & Blind Execution Rules

## 1. Hard Secret Boundary (Enforced by Hooks)
- **NEVER read, grep, cat, source, or print `.env`, `.env.*`, `*.pem`, `*.key`, `secrets/**`, or `*credentials*`**. Direct reads and shell dumps (`env`, `printenv`, `echo $JIRA_API_TOKEN`, `python -c "import os; print(os.environ)"`) are hard-blocked by `PreToolUse` hooks.
- **NEVER hardcode secrets, tokens, private keys, or proxy credentials** (`http://<user>:<pass>@proxy.example.invalid`) into code, tests, fixtures, test data, ADRs, or session logs. Content scanning blocks writes automatically.
- **Discovering Available Env Vars Safely**:
  1. Read `.env.example` (explicitly allowed) for exact variable names and descriptions.
  2. Check the `[SET]`/`[UNSET]` summary auto-injected at `SessionStart`, OR run:
     ```bash
     python3 "$CLAUDE_PROJECT_DIR/.claude/tools/run_with_env.py" --list-vars
     ```
     This command prints **variable names and presence status ONLY** — never values.

## 2. Using `.env` Tokens Without Reading Them (Credential Broker)
Whenever a skill or tool needs real `.env` credentials (e.g., staging integration tests, `DRY_RUN` shadow execution, Mattermost test-channel reporting, staging test-data seeding), invoke it **exclusively** through `.claude/tools/run_with_env.py` with **least-privilege `--group` flags**:

```bash
python3 "$CLAUDE_PROJECT_DIR/.claude/tools/run_with_env.py" \
  --group admin -- <allowlisted-command>
```

Available env groups (defined in `.claude/secrets-policy.json`):
- `admin`: `FAULT_ADMIN_TOKEN` *(secret; the name is configurable via `admin.token_env`)*
- `proxy`: `HTTPS_PROXY` *(secret)*, `HTTP_PROXY` *(secret)*, `NO_PROXY`

In this repository project commands run in Docker through `bash .agent/run.sh`, which does not forward host environment variables. Day-to-day development uses the demo/test fixtures `local-demo-token` and `test-token`, set inside the container command (see `.env.example`). Use the broker only for an allowlisted host-side tool that genuinely needs a real token.

Broker guarantees:
- Injects **only** the requested group(s); strips all other secret vars from child env.
- Blocks inline code execution (`python -c`, `bash -c`, `env`, `echo`) and refuses uncommitted/dirty scripts when injecting secrets unless explicitly human-approved (`--allow-dirty`).
- Automatically redacts raw, URL-encoded, and Base64-encoded secret values from stdout/stderr before returning output.

## 3. Enterprise Data & PII Hygiene
- Before feeding real business specs (式样书), production Jira tickets, or Confluence pages into the workspace, scrub real customer names, employee emails/IDs, internal production URLs, and credentials.
- Use synthetic placeholders (`TESTPROJ`, `TESTSPACE`, `test-user-01@example.invalid`) in all fixtures, UT/IT specs, and test data.
- Customize company-specific forbidden regexes (e.g., internal prod domains or corporate email domains) under `custom_forbidden_patterns` in `.claude/secrets-policy.json`.
