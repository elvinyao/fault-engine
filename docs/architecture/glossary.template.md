# Ubiquitous Language Glossary (`docs/architecture/glossary.md`)

> Owned by `architect`; reviewed by domain/human owner.
> Keep this glossary **alive and concise**: every term below MUST match across functional specs (式样书), production code symbols, UT/IT specs (`docs/test-specs/`), Jira/Confluence test data (`docs/test-data/`), and session logs.
> **Rule (Evans Ch.2 & Ch.14)**: Terms are scoped to a **Bounded Context**. Never assume the same word means the same thing across two contexts without verifying.

## Scope & Last Sync
- **Project / Workstream**: `<project-or-bot-name>`
- **Last Verified Against Code / Fixtures**: `YYYY-MM-DD`
- **Related Context Map**: `docs/architecture/context-map.md`

---

## Bounded Context: `<context-name-1>` (Core / Supporting)

| Term (Ubiquitous Language) | Precise Definition & Invariants | Code Element(s) | Forbidden Synonyms / False Cognates | Spec / Fixture Ref |
| --- | --- | --- | --- | --- |
| `<e.g., EscalationTicket>` | `<Exact business meaning + invariant, e.g., must carry deterministic source_event_id and valid SLA deadline>` | `domain.<ctx>.<Symbol>` | `<Avoid: raw_issue, jira_dict, ticket_data>` | `<REQ-001 / tests/fixtures/...>` |
| `<Term 2>` | `<Definition>` | `domain.<ctx>.<Symbol>` | `<Synonyms to avoid>` | `<Ref>` |

---

## Bounded Context: `<context-name-2>` (External / Supporting)

| Term (Ubiquitous Language) | Precise Definition & Invariants | Code Element(s) | Forbidden Synonyms / False Cognates | Spec / Fixture Ref |
| --- | --- | --- | --- | --- |
| `<e.g., JiraIssuePayload>` | `<Transport representation owned by external Jira REST schema; translated at ACL>` | `bots_core.models.jira.<Symbol>` | `<Do NOT conflate with domain EscalationTicket>` | `<tests/fixtures/jira/...>` |

---

## Model Out Loud — Scenario Walkthrough Notes
Briefly walk through 2–3 core domain scenarios using ONLY the terms above. If a sentence sounds awkward or forces translation between spec terms and code names, refactor the model and glossary together.

1. **Scenario 1 (`<name>`)**: `<Walkthrough sentence(s) using Ubiquitous Language>`
2. **Scenario 2 (`<name>`)**: `<Walkthrough sentence(s) using Ubiquitous Language>`

---

## Contradictions & Open Terminology Decisions (`TODO(human)`)
Contradictions between specs, Jira/Confluence templates, and existing code often reveal a missing domain concept or a hidden Bounded Context split. Never gloss over them silently.

| ID | Conflicting Sources | Observed Contradiction | Hypothesis (Missing Concept vs. Split Context) | Status / Owner |
| --- | --- | --- | --- | --- |
| `TERM-001` | `<Spec §2.1 vs. Jira template>` | `<Describe exact mismatch>` | `<Candidate resolution>` | `TODO(human)` |
