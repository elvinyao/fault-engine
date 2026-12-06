---
name: domain-modeling
description: >
  Guide Phase 5 / Core-Domain Domain-Driven Design (Eric Evans Blue Book): DDD Fitness Gate,
  Ubiquitous Language glossary, As-Is Context Map with 7 relationship patterns, Core Domain
  Distillation, Tactical & Supple Design under domain/<context>/, and executable .importlinter + ADR contracts.
argument-hint: "<scope-or-bot-name> [step: assess|context-map|distill|tactical]"
context: fork
agent: architect
disable-model-invocation: true
---

# Domain-Driven Design Modeling Workflow (`/domain-modeling`)

Input: `$ARGUMENTS`

## Current Architecture & Contracts Snapshot
!`ls -1 docs/architecture/*.md docs/adr/*.md 2>/dev/null || echo "(none)"`

## Required References
Read before modeling:
1. `.claude/rules/25-domain-driven-design.md`
2. `.claude/rules/15-software-design-aposd.md`
3. `.claude/skills/domain-modeling/references/ddd-patterns-cheatsheet.md`
4. `docs/development.md` (current architecture and invariants), existing `docs/architecture/` docs, `Accepted` ADRs, and the real behavior captured in `tests/` (NEVER fabricate external field schemas).

---

## Step 0: DDD Fitness Gate (Mandatory — Do Not Skip)

Before creating any `domain/` model, evaluate whether tactical DDD is warranted for `<scope>`:
1. **Legacy Refactoring Readiness**: If `<scope>` is a legacy bot/service refactor, check `PLAN.md` to confirm **Phase 4 cutover is verified complete** (characterization safety net + shadow diff green). If NOT complete -> **STOP** and report that Phase 5 cannot start yet.
2. **Complexity Threshold Check**: Check whether `<scope>` has genuine business rules, non-trivial invariants, multi-step policies/SLAs, implicit state machines (consider running `/state-machine-audit` first), or conflicting domain terminology across systems.
3. **Go / No-Go Verdict**:
   - **NO-GO (Simple Plumbing / CRUD / Thin API Relay)**: Explicitly recommend stopping at **Phase 4 Hexagonal + ACL** (`clients/`, `ports.py`, `models/`, `usecases/`). Do NOT invent Aggregates or Factories.
   - **GO (Rich Core Domain)**: Proceed to Steps 1–5 (or the requested `step:` sub-phase).

---

## Step 1: Knowledge Crunching & Ubiquitous Language (`step: assess` / full)

1. Create or update `docs/architecture/glossary.md` from `docs/architecture/glossary.template.md`.
2. Ground every candidate term in real code, `tests/fixtures/`, functional specs (式样书), and Jira/Confluence templates.
3. **Model Out Loud**: Walk through 2–3 core scenarios in prose using ONLY glossary terms. Refine names wherever wording feels awkward or forces spec-to-code translation.
4. **Contemplate Contradictions**: Record any conflicting rules across specs, templates, or existing code in the glossary's `TODO(human)` table — treat contradictions as clues to a missing domain concept or a Bounded Context split.

---

## Step 2: As-Is Context Map & Relationship Patterns (`step: context-map` / full)

1. Create or update `docs/architecture/context-map.md` from `docs/architecture/context-map.template.md`.
2. **Map As-Is Terrain First**: Diagram actual current Bounded Contexts and external systems (e.g., Jira, Confluence, Mattermost, legacy services) in a minimal Mermaid `flowchart LR` (3–5 core nodes + prose).
3. **Assign One of Evans's 7 Context Relationship Patterns** to every boundary (see `references/ddd-patterns-cheatsheet.md`):
   - Default to **Anticorruption Layer (`Facade + Adapter + Translator`)** for external/legacy systems.
   - Document governance obligations for `Shared Kernel` (joint CI + consultation) or `Customer/Supplier` (joint automated acceptance tests).
4. **Splinter Audit**: Flag every **Duplicate Concept** and **False Cognate** (same term with divergent meanings across modules).
5. **Trust, But Verify**: List every boundary Translator that needs a dedicated `qa` contract test.

---

## Step 3: Core Domain Distillation (`step: distill` / full)

In `docs/architecture/context-map.md`:
1. Write a <= 1-page **Domain Vision Statement** stating clearly *what IS Core Domain* and *what is explicitly NOT Core*.
2. Classify each subdomain/module into **Core Domain**, **Supporting Subdomain**, **Generic Subdomain**, or **Cohesive Mechanism**, and recommend Core-Domain-first slice priorities for `pm`.

---

## Step 4: Tactical & Supple Model Design — Core Domain Only (`step: tactical` / full)

Create or update `docs/architecture/<scope>-domain-design.md` (keeping diagrams minimal: 3–5 core concepts + prose):
1. **Design It Twice + Interface-Comments-First**: Compare at least 2 distinct domain model options before committing; draft `Protocol` / domain method signatures and contract docstrings up front.
2. **Package by Domain Concept**: Design modules under `domain/<bounded_context>/` (e.g., `domain/approval/`, `domain/sla/`). NEVER organize by technical pattern (`entities/`, `values/`, `services/`).
3. **Building Blocks**:
   - **Entities** (identity continuity + encapsulated transitions), **Immutable `Whole Value` Value Objects** (`@dataclass(frozen=True)`, no bidirectional VO links), and **Stateless Domain Services** (verb-named in Ubiquitous Language, no `*Manager` dumpsters).
   - **Constrained Associations** (unidirectional, qualified, minimal).
   - **Aggregates** (explicit Root, invariant boundary, external refs to Root only, small lock scope, eventual consistency across aggregates).
   - **Factories** (atomic creation vs. reconstitution with broken-invariant repair strategy) and **Repositories** (Aggregate Roots only, caller owns transaction, avoid ambiguous `find_or_create`).
   - **Explicit Policies (Strategy), Constraints, and Composable Specifications** (`is_satisfied_by` + `and_`/`or_`/`not_`).
4. **Supple Design**: Separate Commands from Side-Effect-Free Queries (CQS), favor Closure of Operations (`T op T -> T`), and enumerate explicit **Assertions** (preconditions, postconditions, invariants) for `qa` unit tests.

---

## Step 5: Executable Contracts, ADRs & Handoff Packet

1. **Executable `.importlinter` Contracts**: Add or update contracts enforcing:
   - `domain/<ctx_a>` and `domain/<ctx_b>` independence (`type = independence`).
   - `domain` forbidden from importing HTTP libraries (`requests`, `httpx`, `urllib3`), concrete `clients/`, or `usecases/`.
2. **Draft `Proposed` ADR(s)**: Use `docs/adr/0000-template.md` (`Status: Proposed`, never `Accepted`) with objective `Verification Rule`s for bounded-context boundaries and key Aggregate/ACL decisions.
3. **Return Structured Handoff Packet**:
   - **Human Escalation Queue (`pm` / `PLAN.md`)**: Core Domain boundaries, Context Map, Distillation Document, `Proposed` ADRs, and `TODO(human)` contradictions (with Options & Recommended Option).
   - **`qa` Verification Targets**: Boundary Translator contract tests + Aggregate Invariant / Pre-Post Assertion unit tests.
   - **`dev` Implementation Brief**: Allowed `domain/<ctx>/` modules, Supple Design CQS constraints, and reminder to send a **Model Feedback Note** back to `architect` on any model-vs-code friction (*Hands-On Modelers*).
