# Context Map & Core Domain Distillation (`docs/architecture/context-map.md`)

> Owned by `architect`; changes to **Core Domain boundaries**, **Context Map**, or **Distillation** require human approval (`ESCALATE`).
> **Rule (Evans Ch.14–15)**: Map the **As-Is terrain first** (reality as code and teams actually behave today), then plan incremental To-Be transformations. Keep diagrams minimal (3–5 core concepts + prose).

## 1. Domain Vision Statement (<= 1 Page)
- **System / Workstream**: `<project-or-bot-name>`
- **Core Value Proposition**: `<2–4 sentences: what unique business capability/decision logic makes this system valuable?>`
- **What IS Core Domain**: `<e.g., Approval routing, SLA breach evaluation, cross-system state reconciliation>`
- **What is Explicitly NOT Core (Supporting / Generic)**: `<e.g., Jira/Confluence HTTP transport, proxy auth, Mattermost webhook formatting, cron scheduling>`

---

## 2. Subdomain Classification (Distillation)

| Subdomain / Module | Category | Modeling Strategy | Refactoring Priority | Notes |
| --- | --- | --- | --- | --- |
| `<e.g., approval_routing>` | `Core Domain` | Rich DDD (`domain/approval/`) + Supple Design | **P0 (Focus First)** | `<High business rule churn & invariants>` |
| `<e.g., audit_export>` | `Supporting Subdomain` | Hexagonal (`usecases/` + typed models) | P1 | `<Clear requirements, moderate complexity>` |
| `<e.g., jira_confluence_io>` | `Generic Subdomain` | Shared `bots_core/clients/` + ACL | P2 (Keep Thin) | `<External REST plumbing; no tactical DDD>` |
| `<e.g., retry_backoff_engine>` | `Cohesive Mechanism` | Isolated utility library | P2 | `<Pure technical mechanism extracted out of Core>` |

---

## 3. As-Is Context Map

```mermaid
flowchart LR
    EXT_JIRA["External: Jira REST API"]
    EXT_CONFL["External: Confluence API"]
    EXT_MM["External: Mattermost API"]

    subgraph APP["Target Application"]
        ACL["ACL: External Translators<br/>(Facade + Adapter + Translator)"]
        CORE["Core Context: <CoreName><br/>(domain/<core>/)"]
        SUPP["Supporting Context: <SuppName>"]
    end

    EXT_JIRA -->|"U/D · ACL"| ACL
    EXT_CONFL -->|"U/D · ACL"| ACL
    ACL -->|"Translated Domain Events/VOs"| CORE
    CORE -->|"OHS / Published Language"| SUPP
    CORE -->|"U/D · ACL (Outbound Port)"| EXT_MM
```

*(Label every edge with direction `U/D` or `Symmetric` and one of Evans's 7 patterns: `ACL`, `Conformist`, `Separate Ways`, `Shared Kernel`, `Customer/Supplier`, `OHS`, `Published Language`.)*

---

## 4. Context Integration & Boundary Contract Matrix

| Upstream | Downstream | Relationship Pattern | Boundary Module / Translator | Boundary Contract Test (`qa`) | Sync / Governance Rule |
| --- | --- | --- | --- | --- | --- |
| `Jira REST API` | `<CoreName>` | `Anticorruption Layer (ACL)` | `bots_core/clients/jira_acl.py` | `tests/integration/test_jira_acl.py` | Fixture-derived; fail on unknown breaking schema |
| `<Context A>` | `<Context B>` | `<e.g., Customer/Supplier / OHS>` | `<public port / module>` | `<joint acceptance test path>` | `<.importlinter contract name>` |

---

## 5. Splinters, Duplicate Concepts & False Cognates Audit

| Term / Concept | Context A Meaning | Context B Meaning | Issue Type | Resolution / Decision |
| --- | --- | --- | --- | --- |
| `<e.g., Ticket / Issue>` | `Jira raw REST payload with customfield_*` | `Domain ApprovalRequest with SLA state` | `False Cognate` | Renamed in glossary; strictly translated at ACL |
| `<e.g., RetryPolicy>` | `<Module A implementation>` | `<Module B copy>` | `Duplicate Concept` | `TODO(human)` — consolidate or keep Separate Ways |

---

## 6. Target Evolution Roadmap (To-Be, Incremental Only)
- **Step 1**: `<e.g., Lock As-Is boundaries in .importlinter and add missing ACL translator contract tests>`
- **Step 2**: `<e.g., Extract Core Domain invariants into domain/<core>/ behind proposed ADR-NNNN>`
- **Step 3**: `<e.g., Demote legacy glue after shadow/regression proof>`
- **Related ADRs**: `docs/adr/NNNN-<slug>.md`
- **Executable Contracts**: `.importlinter`
