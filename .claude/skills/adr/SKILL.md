---
name: adr
description: >
  Draft a new numbered Architecture Decision Record (ADR) in docs/adr/NNNN-<slug>.md with
  Status: Proposed, concrete alternatives, consequences, and an executable verification rule.
argument-hint: "<short-kebab-slug> [brief context]"
context: fork
agent: architect
disable-model-invocation: true
---

# Draft Architecture Decision Record

Input: `$ARGUMENTS`

## Existing ADRs
!`ls -1 docs/adr/*.md 2>/dev/null || echo "(none)"`

## Instructions for `architect`
1. Determine the next 4-digit sequence number (`NNNN`) from `docs/adr/`.
2. Read `docs/adr/0000-template.md` and any related existing ADRs or architecture docs.
3. Create `docs/adr/NNNN-<slug>.md` with:
   - `Status: Proposed` (NEVER `Accepted` — human approval is required).
   - **Context**: Concrete technical/business driver and constraints.
   - **Design It Twice — Options Compared**: Sketch at least 2 genuinely distinct structural designs and compare them in a table across *Interface Simplicity / Module Depth*, *Information Hiding*, *Change Amplification*, and *Trade-offs* BEFORE declaring the chosen design.
   - **Decision**: Unambiguous statement of the chosen rule/design and why it beat the alternatives.
   - **Consequences**: Positive outcomes, trade-offs, and migration costs.
   - **Verification Rule**: Exact check `reviewer` or CI runs to enforce this ADR (e.g., `lint-imports` contract, `mypy` config, grep/ruff rule, or code-review checklist item).
4. Update `docs/adr/README.md` index table with the new `Proposed` entry.
5. Return a summary formatted for the `PLAN.md` Human Escalation Queue so the owner can review and promote it to `Accepted`.
