---
name: test-case-design
description: >
  Code-driven test case design & implementation. Reads source code (and optional functional specs)
  to generate structured Unit Test (单体测试 / UT) and Integration Test (连接测试 / IT) specification
  matrices in docs/test-specs/ plus executable automated test suites in tests/unit/ and tests/integration/.
argument-hint: "<target-code-path-or-module> [scope: all|ut|it] [optional-spec-path]"
---

# Code-Driven Test Case Design (Unit & Integration / 单体测试 & 连接测试)

Target: `$ARGUMENTS`

Read `${CLAUDE_SKILL_DIR}/references/ut-it-checklists.md` and `docs/test-specs/unit-test-spec.template.md` / `docs/test-specs/integration-test-spec.template.md` before writing outputs.

## Project Test Conventions (mitmdump-devtest)
- Tests live in flat `tests/test_<area>.py` files with `test_<behavior>` functions (see `AGENTS.md`); place new specs' tests there rather than `tests/unit/` / `tests/integration/` subdirectories.
- Suites run fully offline against local listeners: reuse the helpers in `tests/test_v2_proxy.py` (`upstream`, `running`, `get`, `rule`, `pool_port`) and `tests/test_v2_procman.py` (`run_dir`, `make_data`); there is no `conftest.py`, so import them as `tests/test_v2_ui.py` does. No external services and no tokens.
- UI page tests are Node tests in `tests/js/*.test.mjs` with the fake DOM in `tests/js/fakedom.mjs`; run them on the host with `node --test tests/js/*.test.mjs`.
- Run Python tests only through the runner: `bash .agent/run.sh uv run pytest tests/test_<area>.py -q`, and the full gate `bash .agent/run.sh bash .agent/check.sh`.
- Where this skill says "HTTP replay mocks" or `responses`/`respx`, prefer real local sockets: this project verifies real TCP behavior (resets, timeouts, framing).

## Owner & Output Paths (`qa` agent)
- **Unit Test Spec (单体测试式样书)**: `docs/test-specs/<module>-ut-spec.md`
- **Integration Test Spec (连接测试式样书)**: `docs/test-specs/<module>-it-spec.md`
- **Automated Unit Tests**: `tests/unit/test_<module>.py`
- **Automated Integration Tests**: `tests/integration/test_<module>_integration.py`

## Workflow

### Step 1: Code & Contract Analysis
Read the target module(s), imported models/ports/clients, config, and any linked spec doc. Inventory:
1. Public functions, classes, methods, and entrypoints.
2. Every conditional branch (`if/elif/else`, early returns, exception handlers, loop boundaries).
3. **Implicit state machines** (scattered boolean flags, nullable lifecycle fields, Jira/Confluence status+label combinations, and multi-step partial-failure intermediate states — run `/state-machine-audit` first on complex modules) so every legal transition, illegal transition, and mid-pipeline retry path is tested.
4. Input constraints, nullable/optional fields, default values, and serialization aliases.
5. External boundaries (Jira / Confluence / Mattermost APIs, DB, files, env vars, proxies, retry/429 backoff).
6. Side effects & idempotency invariants.

### Step 2: Design Unit Test Cases (单体测试 / UT)
Focus on isolated, deterministic, zero-network verification:
- Use **Equivalence Partitioning (等价类划分)**, **Boundary Value Analysis (边界值分析)**, **Decision Tables (判定表)**, and **State Transitions (状态迁移)**.
- For usecases injecting `Protocol` ports, use lightweight in-memory **Fake Clients** (avoid brittle deep mocks of internal helpers).
- Assign stable IDs: `UT-<MOD>-001`, `UT-<MOD>-002`, ...
- Cover mandatory categories:
  - Normal / Happy Path (正常系)
  - Boundary Values (境界値: empty string, max length, 0/1/N items, Unicode/Japanese/XML special chars `<>&"'`)
  - Null / Missing Optional Fields (空・Null)
  - Validation & Business-Rule Rejection (異常系)
  - Pure Formatting / Serialization / Escaping (e.g., Confluence Storage Format XHTML escaping, Jira customfield mapping)

### Step 3: Design Integration Test Cases (连接测试 / IT)
Focus on real component collaboration & external contract integrity:
- Wire **entrypoint -> config -> usecase -> real client -> HTTP boundary** (replayed with `responses`/`respx` using scrubbed fixtures, OR parameterized for staging sandbox when explicitly tagged `@pytest.mark.live_integration`).
- Assign stable IDs: `IT-<MOD>-001`, `IT-<MOD>-002`, ...
- Cover mandatory categories:
  - Multi-step API workflows & call ordering (e.g., Jira search -> create issue -> Confluence update page -> Mattermost notify)
  - Auth headers, proxy settings, timeout, HTTP `400`/`401`/`403`/`404`/`409`/`429` retry & backoff, `500`/`502`/`503` handling
  - Partial failure & rollback / compensation behavior (e.g., Jira succeeded but Confluence failed -> how does Mattermost alert behave?)
  - Idempotency & duplicate-trigger safety (re-running same event does not create duplicate ticket/page)
  - `DRY_RUN=true` mode (reads allowed, writes intercepted and logged)
  - Contract drift checks (unexpected extra fields like new Jira `customfield_*`, missing optional response keys)

### Step 4: Write Specs First, Then Automated Tests
1. Populate `docs/test-specs/<module>-ut-spec.md` and `docs/test-specs/<module>-it-spec.md` with clear tables:
   `Case ID | Category | Target Function/Flow | Preconditions / Test Data ID | Input | Expected Output / Side Effects | Spec/Code Ref | Automated Test Ref`
2. Implement executable `pytest` suites under `tests/unit/` and `tests/integration/` referencing each Case ID in docstrings or `@pytest.mark.parametrize(..., ids=[...])`.
3. Run `pytest -v tests/unit/ tests/integration/` and `ruff check tests/` and paste exact output.

## Exit Criteria
- [ ] Every public function & error branch in target code maps to >= 1 UT case.
- [ ] Every external API interaction & multi-system chain maps to >= 1 IT case.
- [ ] UT & IT spec tables match implemented pytest IDs 1-to-1.
- [ ] All automated tests pass green with zero real network calls in default `pytest` run.
- [ ] Any spec ambiguity or suspected code bug is flagged (`TODO(human)` / `KNOWN_ISSUES.md` note) without editing production code.
