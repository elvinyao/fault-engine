---
paths:
  - "docs/adr/**"
  - "docs/architecture/**"
  - "docs/superpowers/**"
  - "docs/development.md"
  - ".importlinter"
---

# Architecture Documentation & ADR Rules

- **Executable Architecture**: Architectural boundaries must be codified in `.importlinter` (or equivalent dependency linter) so CI and `reviewer` verify them automatically — prose alone is insufficient.
- **ADR Lifecycle**:
  - Filename format: `docs/adr/NNNN-<kebab-slug>.md` (4-digit zero-padded sequence).
  - New ADRs created by `architect` MUST start with `Status: Proposed`.
  - Only a human Tech Lead / Owner may promote an ADR to `Status: Accepted`.
  - `reviewer` enforces ONLY `Accepted` ADRs and cites exact ADR numbers (`ADR-0001`).
- **Required ADR Sections**: Context, Decision, Consequences (positive/negative/trade-offs), Alternatives Considered, and Verification Rule (how `reviewer`/CI checks compliance).
- **Unknowns Marked Explicitly**: Facts not visible in source code (deployment topology, external callers, manual ops, proxy or certificate rotation) must be tagged `TODO(human)` in the design spec or ADR that depends on them.
- **Keep the Architecture Doc Current**: `docs/development.md` (architecture, source-file responsibilities, state and concurrency invariants) must change in the same slice as the code it describes.
- **Defer Heavy DDD Until Stable**: During legacy refactoring, keep architecture lightweight (Ports & Adapters / Hexagonal) until safety net and production shadow cutover succeed; only then consider bounded-context extraction.
