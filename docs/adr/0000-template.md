# ADR-NNNN: <Short Decision Title>

- **Status**: `Proposed` *(Only a human may change to `Accepted` / `Deprecated` / `Superseded by ADR-XXXX`)*
- **Date**: YYYY-MM-DD
- **Author**: `architect`
- **Approver (Human)**: `TODO(human)`

## 1. Context
What technical, operational, or business constraint forces a decision now? Reference concrete files, fixtures, or bottlenecks.

## 2. Design It Twice — Options Compared
Sketch at least 2 genuinely distinct designs before selecting one:

| Criterion | Option A: `<name>` | Option B: `<name>` |
| --- | --- | --- |
| Interface Simplicity & Module Depth | ... | ... |
| Information Hiding (what stays encapsulated) | ... | ... |
| Change Amplification / Blast Radius | ... | ... |
| Key Trade-offs | ... | ... |

## 3. Decision
State the chosen option clearly and unambiguously, plus why it outperforms the rejected design(s).

## 4. Consequences
- **Positive**: ...
- **Negative / Trade-offs**: ...
- **Migration / Compatibility Impact**: ...

## 5. Verification Rule (For `reviewer` & CI)
How can `reviewer` or CI verify compliance objectively?
- Automated check: *(e.g., `lint-imports`, `mypy --strict`, `ruff` rule, grep command)*
- Manual diff check: *(exact pattern to accept or reject)*
