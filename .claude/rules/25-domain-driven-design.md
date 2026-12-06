---
paths:
  - "domain/**"
  - "**/domain/**"
  - "docs/architecture/**"
  - "docs/adr/**"
---

# Domain-Driven Design Rules (Internalized from Eric Evans's Blue Book)

Apply DDD strictly where business complexity pays for it. Simple plumbing stays Hexagonal + ACL; complex Core Domains gain Ubiquitous Language, crisp Bounded Contexts, and Supple Design.

## 1. DDD Fitness Gate (Anti-Overengineering — Ch.4 & Ch.17)
- **Skip Tactical DDD for Simple Plumbing**: Pure data-sync bots, thin CRUD endpoints, and straightforward ETL pipelines MUST stop at Phase 4 Hexagonal + Anti-Corruption Layer (`clients/`, `ports.py`, `models/`, `usecases/`). Never force Aggregates or Factories onto trivial scripts.
- **Activation Criteria**: Enter `domain/` modeling ONLY when genuine business rules, non-trivial invariants, multi-step policies/SLAs, or conflicting terminology across systems exist — and for legacy refactors, ONLY after Phase 4 cutover is verified complete.

## 2. Knowledge Crunching & Ubiquitous Language (Ch.1–3, Ch.9)
- **One Shared Language Per Bounded Context**: Maintain `docs/architecture/glossary.md` and keep terms aligned 1:1 across functional specs (式样书), code symbols, UT/IT specs (`docs/test-specs/`), usage docs and scenario examples (`docs/usage.md`, `examples/scenarios.yaml`), and session logs.
- **Model Out Loud**: Walk through core scenarios in prose using model names; if explaining a workflow feels convoluted or requires translating "spec terms" to "code terms", refine model and vocabulary together.
- **Contemplate Contradictions**: Conflicting rules between specs, templates, or code usually expose a missing domain concept or a hidden Bounded Context split. Surface them explicitly (`TODO(human)` / `ESCALATE`) instead of papering over them.
- **Minimal Living Diagrams**: *"The model is not the diagram."* Keep diagrams tiny (3–5 core concepts + concise prose) and archive obsolete docs.

## 3. Strategic Design: Context Map & Core Distillation (Ch.14–15)
- **Map As-Is Terrain First**: Document actual current Bounded Contexts and integrations in `docs/architecture/context-map.md` before designing incremental To-Be transitions.
- **Choose Explicitly From Evans's 7 Context Relationship Patterns**:
  - *Anticorruption Layer (`Facade + Adapter + Translator`)* (default for external APIs like Jira/Confluence/Mattermost and legacy systems), *Conformist*, *Separate Ways*, *Shared Kernel* (requires joint CI + cross-team consultation), *Customer/Supplier* (requires joint automated acceptance tests), *Open Host Service (OHS)*, and *Published Language*.
- **Splinter Audit**: Actively detect **Duplicate Concepts** and **False Cognates** (same word meaning different things across modules, e.g., Jira transport `Issue` vs. domain `ApprovalRequest`).
- **Trust, But Verify at Context Boundaries**: Every ACL / context translator MUST have dedicated boundary contract tests owned by `qa`.
- **Distillation**: Maintain a <= 1-page *Domain Vision Statement* classifying **Core Domain** vs. **Supporting Subdomains**, **Generic Subdomains**, and **Cohesive Mechanisms**. Prioritize Core Domain work first. Any change to **Core Domain boundaries, Context Map, or Distillation** requires human escalation (`ESCALATE`).

## 4. Tactical Building Blocks & Packaging Inside `domain/` (Ch.4–7, Ch.9)
- **Layered Isolation**: Keep Application (`usecases/`) thin (orchestration, I/O ports, transaction boundaries); keep business rules and invariants inside `domain/`, free of HTTP clients, raw `dict` payloads, or transport schemas.
- **Package by Cohesive Domain Concept, NEVER by Pattern**: Organize `domain/` by bounded context / domain concept (e.g., `domain/approval/`, `domain/sla/`). NEVER organize by technical stereotype (`domain/entities/`, `domain/values/`, `domain/services/` — Evans Ch.7 anti-pattern). Enforce inter-context isolation in `.importlinter`.
- **Entity vs. Value Object vs. Domain Service**:
  - *Entity*: defined by continuous identity across state transitions; guard state behind intention-revealing methods.
  - *Value Object (`Whole Value`)*: defined solely by attributes; MUST be immutable (`@dataclass(frozen=True)`), side-effect-free, and never hold bidirectional links to other VOs.
  - *Domain Service*: stateless operation spanning multiple domain objects; name after a domain verb/activity in the Ubiquitous Language — NEVER create `*Manager` / `*Helper` dumpsters.
- **Constrain Associations**: Prefer unidirectional traversal, qualify keys, and prune nonessential associations.
- **Aggregates, Factories & Repositories**:
  - *Aggregate*: single invariant & consistency boundary. External references point ONLY to the **Aggregate Root**; cross-aggregate updates use eventual consistency; avoid oversized high-contention aggregates.
  - *Factory*: encapsulate complex atomic creation; clearly distinguish fresh creation from **reconstitution** (persisted/external state with explicit broken-invariant handling).
  - *Repository*: collection-like abstraction for **Aggregate Roots only**. Callers (`usecases/`) own transactions; avoid mushy `find_or_create` semantics unless idempotency is an explicit domain contract.
- **Make Implicit Concepts Explicit**: Elevate hidden conditions, rules, and constraints into named **Policies (Strategy)**, **Constraints**, and composable **Specifications** (`is_satisfied_by` + `and_`/`or_`/`not_`).

## 5. Supple Design (Ch.10)
- **Intention-Revealing Interfaces**: Names and signatures communicate domain effects without exposing implementation mechanics.
- **Side-Effect-Free Functions (CQS)**: Strictly separate Commands (mutate state) from Queries (pure computations returning Value Objects).
- **Assertions**: State preconditions, postconditions, and aggregate invariants explicitly (docstrings + guards) and lock them with unit tests.
- **Standalone Classes & Closure of Operations**: Minimize intra-domain dependencies; prefer closed operations (`T op T -> T`, e.g., `Money + Money -> Money`, `Spec.and_(Spec) -> Spec`) and split modules along **Conceptual Contours** (natural axes of change).

## 6. Hands-On Modelers — Closed Model ↔ Code Feedback Loop (Ch.3 & Ch.17)
- Prevent "Ivory Tower Architecture": `architect` grounds every domain model in real fixtures and code, while `dev` **Scrutinizes Awkwardness** during implementation — returning a structured **Model Feedback Note** to `architect` whenever code friction reveals a missing concept or invariant mismatch, rather than silently degrading domain objects into anemic data bags.
