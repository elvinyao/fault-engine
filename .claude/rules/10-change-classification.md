# Change Classification & Human Escalation Matrix

## PR / Commit Type Prefixes
This repository uses conventional prefixes (see `AGENTS.md`: concise `feat: ...` subjects). Every slice, commit and PR title MUST start with exactly one:
- `refactor:` — Pure relocation, renaming, extraction or typing with **zero behavior change**: wire format, fault actions, timing semantics, admin API responses and CLI output stay identical, and existing tests pass unchanged.
- `feat:` — New behavior or capability. Requires regression tests, updated `docs/usage.md` / `docs/scenarios.md`, and scenario examples when behavior is user-visible. **Requires human review (`ESCALATE`).**
- `fix:` — Bug fix, reproduced first by a failing regression test. **Requires human review (`ESCALATE`).**
- `test:` — Adding or strengthening tests without relaxing assertions.
- `docs:` — Plans, architecture docs, ADRs, playbooks, verification records or session logs.
- `chore:` — Tooling, runner, dependencies, CI and `.claude/` configuration.

Some agent and skill text inherited from the template uses older prefixes. Read them as: `move:` / `types:` → `refactor:`, `logic:` → `feat:` or `fix:`, `testdata:` → `test:`.

Never mix a `refactor:` with a `feat:`/`fix:` in one slice.

## Mandatory Human Escalation Triggers (`ESCALATE`)
AI agents MUST NOT self-approve and MUST escalate to a human in `PLAN.md` whenever ANY of the following occurs:
1. Any `feat:` or `fix:` PR, or a discovered legacy bug fix.
2. Any change to admin security: token handling (`admin.token_env`), the Host/Origin guard or `admin.allowed_hosts` defaults, or loopback-only host port publishing in `.agent/run.sh`.
3. Weakening, skipping or deleting an existing test, including real TCP reset (`ECONNRESET`, errno 104) and backend-call assertions.
4. Creating or modifying an ADR (`docs/adr/`), or changing `.importlinter` contracts to relax a boundary.
5. Changing pinned protocol dependencies (`mitmproxy`, `h11`) or `src/fault_engine/http1_compat.py`.
6. Ambiguity in a requirement or design spec that affects observable fault behavior.
