# Integration Test Specification (连接测试式样书): `<module-or-flow-name>`

- **Target Flow**: `Entrypoint -> Config -> Usecase -> Client(s) -> External API(s)`
- **Systems Involved**: Jira / Confluence / Mattermost / *(other)*
- **Automated Test Suite**: `tests/integration/test_<module>_integration.py`
- **Execution Mode**: HTTP Replay (`responses`/`respx`, default CI) + optional `@pytest.mark.live_integration` (staging sandbox)
- **Author**: `qa` | **Reviewer Verdict**: `Pending`

## 1. System Integration Topology
```mermaid
flowchart LR
    Trigger["Trigger / Event"] --> Entry["Bot Entrypoint"]
    Entry --> Usecase["Usecase Layer"]
    Usecase --> Jira["Jira API"]
    Usecase --> Confl["Confluence API"]
    Usecase --> MM["Mattermost API"]
```

## 2. Integration Test Case Matrix

| Case ID | Scenario Type | Flow / Systems | Preconditions & Test Data (`TD-*`) | Trigger / Mocked API Responses | Expected Outbound Call Order & Final State | Spec Ref | Pytest ID |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `IT-MOD-001` | E2E 正常系 | Jira + Confl + MM | `TD-JIRA-001`, `TD-CONFL-001` | All endpoints `200/201` | 1. Jira JQL dedupe `GET` -> 2. Jira `POST` -> 3. Confl `PUT` (v+1) -> 4. MM `POST` | `REQ-001` | `test_e2e_happy_path` |
| `IT-MOD-002` | 冪等性 (Idempotency) | Jira + Confl | `TD-JIRA-005` (existing label) | Jira JQL returns existing issue | Skips `POST /issue`; updates or skips cleanly with zero duplicate ticket | `REQ-005` | `test_idempotent_replay` |
| `IT-MOD-003` | 競合 (409 Conflict) | Confluence | `TD-CONFL-003` (stale version) | First `PUT` returns `409`, refetch returns v+1 | Re-fetches latest version & retries `PUT` (or raises alert per spec) | `REQ-006` | `test_confluence_version_conflict` |
| `IT-MOD-004` | 限流 (429 Retry) | Jira | `TD-JIRA-001` | 1st call `429 Retry-After: 1`, 2nd `201` | Respects backoff & succeeds on retry | `REQ-007` | `test_jira_rate_limit_retry` |
| `IT-MOD-005` | 部分失敗 (Partial Fail) | Jira ok, Confl 500 | `TD-JIRA-001`, `TD-CONFL-001` | Jira `201`, Confluence `500` | Logs error & notifies Mattermost failure alert with created Jira key | `REQ-008` | `test_partial_failure_alert` |
| `IT-MOD-006` | `DRY_RUN=true` | All | `TD-JIRA-001`, `TD-CONFL-001` | `DRY_RUN=true` | `GET` calls sent; ZERO `POST/PUT/DELETE` sent; JSONL dry-run log written | `REQ-009` | `test_dry_run_blocks_writes` |

## 3. Environment & Cleanup Notes
- Staging sandbox tests MUST use `TESTPROJ` / `TESTSPACE` and cleanup label `test-data`.
- Unregistered HTTP requests MUST fail immediately in replay mode.
