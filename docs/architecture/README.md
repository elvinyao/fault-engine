# Architecture Documentation (`docs/architecture/`)

Owned exclusively by the `architect` agent.

## Recommended Documents
- `overview.md` — High-level C4 Context & Container diagrams (Mermaid `flowchart TD` / `graph LR`).
- `<module-or-bot>-design.md` — Target Hexagonal layout (`clients/`, `ports.py`, `models/`, `usecases/`), shared client reuse plan, and Anti-Corruption Layer (ACL) field mapping tables derived from `tests/fixtures/`.
- `glossary.md` *(Phase 5 / Core Domain — init from `glossary.template.md` via `/domain-modeling`)* — Living Ubiquitous Language glossary per Bounded Context, synced with specs, code, UT/IT specs, and Jira/Confluence test data.
- `context-map.md` *(Phase 5 / Core Domain — init from `context-map.template.md` via `/domain-modeling`)* — <= 1-page Domain Vision Statement, Subdomain Distillation, As-Is Context Map (Evans's 7 relationship patterns), and False Cognate audit (only after Phase 4 cutover is verified complete for legacy refactors).
