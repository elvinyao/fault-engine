---
paths:
  - "**/*.tsx"
  - "**/*.jsx"
  - "**/*.vue"
  - "**/*.svelte"
  - "**/*.html"
  - "**/*.css"
  - "**/*.scss"
  - "**/components/**"
  - "**/ui/**"
---

# UI Design & Frontend Development Rules

- **Avoid unnecessary secondary labels and descriptions. Let the layout do the explaining.**
  - Rely on clear visual hierarchy, spatial grouping, alignment, typography scale, and whitespace instead of piling helper text, redundant subtitles, explanatory paragraphs, or decorative badges onto every card, header, or field.
  - Do not repeat information already obvious from section context, column headers, button verbs, or proximity.
  - Keep action labels short and direct (verb + object when needed), avoiding filler copy like "Click here to..." or "Use this section to...".
- **Preserve Essential Clarity & Accessibility (Do Not Over-Strip)**:
  - Keep semantic labels and accessible attributes (`label`, `aria-label`, `aria-describedby`) for screen readers and keyboard navigation.
  - Keep concise, actionable validation error messages and explicit consequence warnings for irreversible/destructive actions (e.g., permanent delete, production cutover).
  - Surface non-obvious constraints (e.g., exact format/unit/limit) inline only when the user cannot infer them from the control itself.
- **Avoid Impossible UI States**:
  - Model mutually exclusive view states (e.g., `idle | loading | error | ready`) as an explicit discriminated state rather than overlapping booleans (`isLoading && hasError && isEditing`).
