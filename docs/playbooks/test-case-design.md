# Playbook B: 代码驱动测试用例设计与实现（单体测试 UT + 连接测试 IT）

本 Playbook 用于从现有或重构后的源代码（结合可选式样书）出发，系统化产出**单体测试（Unit Test）**与**连接测试（Integration Test）**两套结构化测试式样书及可运行的 `pytest` 自动化测试。

---

## 1. 调用方式

```text
/test-case-design <target-code-path-or-module> all [optional-spec-path]
```

推荐编排顺序：
1. `qa` 读取目标源码与可选式样书，产出：
   - 单体测试式样书：`docs/test-specs/<module>-ut-spec.md`
   - 连接测试式样书：`docs/test-specs/<module>-it-spec.md`
   - 自动化单体测试：`tests/unit/test_<module>.py`
   - 自动化连接测试：`tests/integration/test_<module>_integration.py`
2. `qa` 运行 `pytest -v tests/unit/ tests/integration/` 与 `ruff check tests/` 并贴出完整输出。
3. `reviewer` 审核分支覆盖完整性、Case ID 1-to-1 追踪、无真实外网调用、无弱化断言。
4. `scribe`（`/session-log`）归档本次测试设计与发现的潜在 Bug（同步到 `KNOWN_ISSUES.md`）。

---

## 2. 单体测试（UT）vs 连接测试（IT）划分原则

| 维度 | 单体测试（UT / `tests/unit/`） | 连接测试（IT / `tests/integration/`） |
| --- | --- | --- |
| **验证目标** | 单个函数/类/模型/Usecase 的内部逻辑、边界条件、异常分支 | 多组件协作链路（Entrypoint → Config → Usecase → Client → HTTP 协议） |
| **外部依赖处理** | 使用内存 Fake `Protocol` Client（零网络、零外部 IO） | 使用真实 Client + HTTP 边界回放（`responses`/`respx`）或显式标记 `@pytest.mark.live_integration` 的测试环境 |
| **必测视角** | 等价类、边界值、Null/缺失键、CJK/XML 转义、时区、Pydantic 校验与 `customfield_*` 映射、业务判定表 | 多系统串联（Jira → Confluence → Mattermost）、调用顺序、400/401/403/404/409/429/5xx、超时与重试、部分失败补偿、幂等防重、`DRY_RUN` |
| **编号规范** | `UT-<MODULE>-001` | `IT-<MODULE>-001` |

---

## 3. 质量门禁
- 式样书中的每一条 `UT-*` / `IT-*` 必须与 `pytest` 用例 ID 一一对应。
- 发现源码逻辑缺陷时，`qa` **不修改生产代码**，而是记录期望行为与复现测试（必要时标记 `xfail(strict=True)` 或写入 `KNOWN_ISSUES.md`），交给 `pm` 排期 `dev` 修复。
