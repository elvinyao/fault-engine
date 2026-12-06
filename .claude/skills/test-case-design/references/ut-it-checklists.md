# Unit Test (单体测试) & Integration Test (连接测试) Design Checklists

## 1. Unit Test (UT) Coverage Matrix

| Dimension | Mandatory Test Cases to Consider |
| --- | --- |
| Equivalence & Boundaries | Min-1, Min, Min+1, Max-1, Max, Max+1; empty list `[]`, single item `[x]`, large list |
| Null & Optionality | `None`, missing dict key, empty string `""`, whitespace-only `"   "` |
| Encoding & Escaping | Japanese / Chinese multibyte text, emojis, newlines `\r\n`, HTML/XML chars `< > & " '`, Markdown/Confluence macro delimiters |
| Time & Timezone | UTC vs JST (`+09:00`), month-end / leap-year / DST boundaries (frozen with `freezegun`) |
| Mapping & ACL | Jira `customfield_xxxxx` present/missing/null, unknown extra fields preserved (`extra="allow"`), enum unknown value |
| Business Rules | Every branch of decision table; state transition allowed vs. illegal transitions |
| Exceptions | Invalid input raises expected domain exception with clear message (no raw `KeyError` leak) |

## 2. Integration Test (IT) Coverage Matrix

| Dimension | Mandatory Test Cases to Consider |
| --- | --- |
| End-to-End Flow | Full chain across components: Entrypoint -> Config -> Usecase -> Client -> HTTP Mock/Sandbox |
| Call Order & Payloads | Exact sequence of `GET`/`POST`/`PUT` calls, URL paths, query params, headers, JSON/XHTML bodies |
| HTTP Error Handling | `400 Bad Request`, `401 Unauthorized`, `403 Forbidden`, `404 Not Found`, `409 Conflict` (Confluence version conflict!), `429 Too Many Requests` (`Retry-After`), `500/502/503`, connection timeout |
| Partial Failure | Step 1 (Jira create) succeeds, Step 2 (Confluence update) fails -> verify logging, Mattermost alert, and no silent corruption |
| Idempotency / Replay | Running the same event twice produces 1 Jira ticket / 1 Confluence page, not 2 |
| Pagination | Jira/Confluence paginated search (`startAt` / `limit` / `isLast=false`) across >= 2 pages and 0 results |
| Proxy & Auth | Corporate proxy env vars, token header injection, credential redaction in logs |
| Mode Toggles | `DRY_RUN=true` blocks all writes while performing reads; feature flag switches legacy vs. new path |

## 3. Case ID Convention
- `UT-<MODULE>-001` (e.g., `UT-JIRA-001`, `UT-SYNC-012`)
- `IT-<MODULE>-001` (e.g., `IT-SYNC-001`, `IT-CONFL-004`)
- Map each pytest test function or parametrize ID directly to its Spec Case ID so coverage audits are automatic.
