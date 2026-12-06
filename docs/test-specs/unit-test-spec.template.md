# Unit Test Specification (单体测试式样书): `<module-name>`

- **Target Source File(s)**: `src/...` / `bots_core/...`
- **Related Functional Spec**: `<spec-path or N/A>`
- **Automated Test Suite**: `tests/unit/test_<module>.py`
- **Author**: `qa` | **Reviewer Verdict**: `Pending`

## 1. Scope & Test Strategy
- Functions / classes covered: `...`
- Out of scope (covered in IT): Real HTTP transport, multi-system orchestration, live staging APIs.
- Doubles used: In-memory Fake `Protocol` clients only (no internal helper patching).

## 2. Unit Test Case Matrix

| Case ID | Category | Target Function / Branch | Preconditions / Test Data ID | Input | Expected Return / Exception / Side Effects | Spec / Code Ref | Pytest ID |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `UT-MOD-001` | 正常系 (Normal) | `func_name()` | `TD-JIRA-001` | Valid full input | Returns expected model | `REQ-001` / `file.py:25` | `test_func_normal` |
| `UT-MOD-002` | 境界値 (Boundary) | `func_name()` | `TD-JIRA-003` | Max-length / `<>&"'` / CJK | Escaped & accepted without truncation error | `REQ-002` / `file.py:31` | `test_func_boundary_chars` |
| `UT-MOD-003` | 空・Null (Null/Empty) | `func_name()` | `N/A` | Optional field `None` / omitted | Applies documented default | `REQ-003` / `file.py:40` | `test_func_optional_none` |
| `UT-MOD-004` | 異常系 (Error) | `func_name()` | `TD-JIRA-006` | Missing required key | Raises `ValidationError` / domain error | `REQ-004` / `file.py:45` | `test_func_missing_required` |

## 3. Discovered Ambiguities / Suspected Bugs
- `TODO(human)`: *(List any spec/code mismatch; log confirmed legacy bugs in `KNOWN_ISSUES.md`)*
