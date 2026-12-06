# Test Specifications (`docs/test-specs/`)

Owned by the `qa` agent. Every automated test suite under `tests/unit/` and `tests/integration/` should correspond 1-to-1 with a spec file here:

- `<module>-ut-spec.md` — Unit Test Specification (单体测试式样书), copied from `unit-test-spec.template.md`
- `<module>-it-spec.md` — Integration Test Specification (连接测试式样书), copied from `integration-test-spec.template.md`

Generate via `/test-case-design <target-code-path> all`.
