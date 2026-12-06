---
paths:
  - "src/**"
  - "app/**"
  - "lib/**"
  - "bots_core/**"
  - "bots/**"
  - "docs/architecture/**"
  - "docs/adr/**"
---

# Software Design Principles (Internalized from APOSD 2e)

Fight complexity at its roots (**Dependencies** and **Obscurity**), measured by three symptoms: **Change Amplification** (small change touches many files), **Cognitive Load** (how much a reader must hold in head), and **Unknown Unknowns** (not knowing what else must change).

## 1. Deep Modules & Pull Complexity Downwards
- **Deep Modules**: Maximize functionality hidden behind a small, simple interface. Avoid shallow wrappers, one-line pass-throughs, trivial getters/setters that expose internals, and boilerplate decorators that add interface surface without real abstraction.
- **Make the Common Case Effortless**: Avoid *Overexposure* — never force callers of common operations to configure rarely used parameters or understand underlying transport quirks.
- **Pull Complexity Downwards**: Absorb unavoidable complexity (HTTP retries, 429 backoff, proxy rotation, XML escaping, Jira `customfield_*` mapping, sensible defaults) inside `clients/` or core modules rather than leaking flags or raw exceptions upward to `usecases/` callers.

## 2. Information Hiding Over Temporal Decomposition
- **Decompose by Hidden Knowledge, Never Execution Order**: Group code around shared design decisions (e.g., Jira REST schema, Confluence Storage Format), NOT sequential steps (`read -> transform -> write` sharing the same raw `dict` across modules = *Information Leakage* + *Temporal Decomposition*).
- **Different Layers, Different Abstractions**: Adjacent layers must offer distinct abstractions. Eliminate *Pass-Through Methods* and *Pass-Through Variables* (use dependency injection or a structured context object).
- **Separate General-Purpose from Special-Purpose**: Slightly general-purpose modules are deeper and cleaner. Keep general client/infrastructure code free of single-bot special cases.
- **Together vs. Apart**: Merge *Conjoined Methods* that cannot be understood independently; do not shatter cohesive logic into tiny fragments that force constant jumping.

## 3. Define Errors & Special Cases Out of Existence *(New Code / `logic:` / Phase 5 Only)*
- Prefer semantics where edge cases behave naturally without special-case `if/elif` proliferation.
- Handle errors at the lowest layer that can resolve them completely (**Exception Masking**) or collapse many fine-grained handlers into one higher-level handler (**Exception Aggregation**). Fail fast on truly unrecoverable internal corruption rather than inventing fragile recovery paths.

## 4. Comments as Design Tools & Living Code Knowledge
- **Describe What Is NOT Obvious From Code**: Capture higher-level abstractions, invariants, preconditions, side effects, and cross-module contracts. Never write comments that merely repeat the code.
- **Interface Docs Hide Implementation**: Public docstrings and `Protocol` comments explain *what* and contracts — never leak internal implementation details.
- **Comments Belong in Code, Not Commit Logs**: If future maintainers must know *why* a subtle guard or quirk exists (e.g., why a Jira label check or `exclude_none=False` is required), document it next to the code so it is never accidentally deleted during future refactors.
- **Keep Comments Synchronized**: Update adjacent comments in the same diff whenever code behavior changes; document each decision once to avoid drift.

## 5. Precision Naming, Consistency, Obviousness & Performance
- **Precise Names**: Avoid vague identifiers (`data`, `info`, `manager`, `handle`, `process`). If a name is *Hard to Pick* or a docstring is *Hard to Describe* concisely, treat it as a **design Red Flag** and rethink the abstraction.
- **Local Consistency**: Strictly match surrounding codebase conventions (naming, error style, formatting). Schedule repo-wide style migrations as separate slices; never mix a second convention locally.
- **Optimize for Readability & What Matters**: Make the critical path and key invariants obvious; hide secondary plumbing.
- **Measure Before Optimizing**: Clean, special-case-free designs are usually fast. Never sacrifice modularity for unmeasured micro-optimizations.

## 6. Scope Boundary With Zero-Degradation Refactoring
- **During `move:` / `types:` slices (Phase 2–3)**: NEVER opportunistically refactor unrelated logic or alter error semantics (APOSD Ch.10/Ch.16). Preserve outbound snapshot behavior 1:1; log surrounding design debt in `PLAN.md` or legacy bugs in `KNOWN_ISSUES.md` for a dedicated follow-up slice.
- **During new features, `logic:` slices, and Phase 5**: Apply strategic programming in full — working code is not enough; leave module boundaries deeper and cleaner.
