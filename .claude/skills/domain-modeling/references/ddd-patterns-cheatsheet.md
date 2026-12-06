# DDD Patterns Cheatsheet (Eric Evans Blue Book — Python Edition)

Quick reference for `architect`, `dev`, `qa`, and `reviewer` during Phase 5 / Core-Domain modeling.

---

## 1. DDD Fitness Gate — Go vs. Stop at Hexagonal + ACL

| Signal | Stay at Phase 4 Hexagonal + ACL | Enter Phase 5 Tactical DDD (`domain/`) |
| --- | --- | --- |
| Primary job | Relay/sync fields between Jira, Confluence, Mattermost | Enforce multi-rule policies, SLAs, approvals, or complex lifecycles |
| State & invariants | Stateless or 1–2 simple flags | Cross-field invariants, multi-step transitions, partial-failure recovery |
| Terminology | 1:1 with single external API | Specs, tickets, and code clash on meanings (False Cognates) |
| Change rate | Stable plumbing | Frequent business-rule changes in a high-value Core Domain |

---

## 2. Evans's 7 Context Relationship Patterns

| Pattern | Direction | When to Choose | Mandatory Guardrail |
| --- | --- | --- | --- |
| **Anticorruption Layer (ACL)** | Upstream → Downstream | External APIs (Jira/Confluence/Mattermost) or legacy systems whose model would corrupt Core | `Facade + Adapter + Translator`; fixture-derived; dedicated `qa` contract tests |
| **Conformist** | Upstream → Downstream | Upstream model is good enough and you have zero leverage to change it; translation cost > benefit | Isolate upstream types inside boundary; accept upstream breaking changes |
| **Separate Ways** | None | Integration cost outweighs business value; contexts need zero shared model | Keep zero shared code; tolerate deliberate duplication |
| **Shared Kernel** | Symmetric | Two tightly coupled contexts managed by closely coordinating teams | Explicit small shared package; **joint CI suite**; never edit without cross-team consultation |
| **Customer / Supplier** | Upstream → Downstream | Downstream depends on upstream and can negotiate schedule/contracts | **Joint automated acceptance tests** run in upstream CI |
| **Open Host Service (OHS)** | Upstream → Many Downstream | Multiple consumers need consistent access to one context | Versioned public protocol/interface; internal model stays private |
| **Published Language** | Shared Schema | Standard interchange format (JSON Schema / Protobuf / OpenAPI) paired with OHS | Schema versioned and validated at boundaries |

### ACL Internal Anatomy (`Facade + Adapter + Translator`)
- **Facade**: Simplifies a complex external system into the few coarse operations your domain actually needs (e.g., `JiraTicketingFacade`).
- **Adapter**: Wraps transport mechanics (HTTP client, pagination, `429 Retry-After`, proxy config, idempotency check) behind a domain `Protocol`.
- **Translator**: Pure, side-effect-free conversion between external DTOs (e.g., `JiraIssuePayload` with `customfield_10042`) and domain Value Objects/Entities (e.g., `ApprovalRequest`). **Ideal unit/contract test seam for `qa`.**

---

## 3. Tactical Building Blocks & Supple Design in Python

### Packaging: Right vs. Anti-Pattern (Evans Ch.7)
```text
# RIGHT — Package by cohesive domain concept (enforced by .importlinter)
domain/
├── approval/          # ApprovalRequest (Aggregate Root), ApproverDecision (VO), ApprovalPolicy (Spec)
└── sla/               # SlaWindow (VO), BreachPolicy (Service/Spec), ClockPort (Protocol)

# WRONG — Never package by tactical stereotype (forces cross-module leakage & low cohesion)
domain/
├── entities/          # FORBIDDEN
├── values/            # FORBIDDEN
└── services/          # FORBIDDEN
```

### Value Object (`Whole Value` + Closure of Operations + CQS)
```python
from __future__ import annotations
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class BusinessHours:
    """Immutable Whole Value; closed under addition and subtraction."""

    minutes: int

    def __post_init__(self) -> None:
        if self.minutes < 0:
            raise ValueError("BusinessHours cannot be negative")

    def add(self, other: BusinessHours) -> BusinessHours:
        return BusinessHours(self.minutes + other.minutes)
```

### Composable Specification (`Closure of Operations`, Side-Effect-Free)
```python
from __future__ import annotations
from abc import ABC, abstractmethod
from typing import Generic, TypeVar

T = TypeVar("T")


class Specification(ABC, Generic[T]):
    @abstractmethod
    def is_satisfied_by(self, candidate: T) -> bool: ...

    def and_(self, other: Specification[T]) -> Specification[T]:
        return _AndSpec(self, other)

    def or_(self, other: Specification[T]) -> Specification[T]:
        return _OrSpec(self, other)

    def not_(self) -> Specification[T]:
        return _NotSpec(self)


class _AndSpec(Specification[T]):
    def __init__(self, left: Specification[T], right: Specification[T]) -> None:
        self._left, self._right = left, right

    def is_satisfied_by(self, candidate: T) -> bool:
        return self._left.is_satisfied_by(candidate) and self._right.is_satisfied_by(candidate)


class _OrSpec(Specification[T]):
    def __init__(self, left: Specification[T], right: Specification[T]) -> None:
        self._left, self._right = left, right

    def is_satisfied_by(self, candidate: T) -> bool:
        return self._left.is_satisfied_by(candidate) or self._right.is_satisfied_by(candidate)


class _NotSpec(Specification[T]):
    def __init__(self, spec: Specification[T]) -> None:
        self._spec = spec

    def is_satisfied_by(self, candidate: T) -> bool:
        return not self._spec.is_satisfied_by(candidate)
```

### Aggregate & Repository Quick Checklist
- **Root-Only Entry**: External objects hold references ONLY to the Aggregate Root's ID (never hold direct mutable references to child entities inside another aggregate).
- **Single-Transaction Invariant**: Every mutation method on the Root enforces all aggregate invariants atomically; cross-aggregate consistency is eventual (handled in `usecases/`).
- **Factory vs. Reconstitution**: Separate `create_new(...)` (strict invariants) from `reconstitute(...)` (reloading persisted/external state where legacy corruption must be surfaced or repaired explicitly).
- **Repository Discipline**: One Repository per Aggregate Root (`Protocol` in `domain/`, implementation in `clients/`/`adapters/`); caller (`usecases/`) manages transaction scope; avoid ambiguous `find_or_create`.

---

## 4. Model Feedback Note Template (`dev` → `architect`, Hands-On Modelers Loop)

When implementing `domain/` reveals awkwardness, missing concepts, or performance clashes (*Scrutinize Awkwardness*), `dev` sends this note to `architect` instead of hacking around the model:

```markdown
### Model Feedback Note
- **Slice / Module**: `<domain/<ctx>/file.py>`
- **Observed Friction**: `<e.g., Cannot enforce invariant X without querying 2nd aggregate / Term Y requires awkward translation>`
- **Code / Fixture Evidence**: `<file:line or fixture path>`
- **Candidate Model Adjustment**: `<Proposed VO / Specification / Aggregate boundary tweak>`
- **Impact**: `<Affects glossary / context-map / Proposed ADR?>`
```
