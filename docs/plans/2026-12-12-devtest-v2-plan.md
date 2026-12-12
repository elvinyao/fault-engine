# devtest v2 实现计划

依据：[v2 spec](../specs/2026-12-12-devtest-v2-design.md)（含 §11.1 M0 结论）。分支 `claude/devtest-v2-impl`，不合并 main。

## 做法

- 新包 `src/devtest/` 与旧包 `fault_engine` 并存，旧测试保持通过；最后一块删除旧包中被替代的部分。
- 每块先写行为测试再实现；每块结束必须通过 `ruff format --check`、`ruff check`、`ty check` 和全部 pytest（已知环境失败 `test_ipv6_wildcard_advertises_reachable_loopback` 除外）。
- 每块结束做一次独立审查（另起子代理只读审查 diff），修完再进下一块。
- 网络行为一律用真实 mitmdump 子进程 + 原始 socket 断言；RST 断言保留 errno 104。
- 不新增运行期依赖（JSONPath 子集、文件监视、YAML 定位都自己实现）。

## 模块

| 模块 | 职责 |
| --- | --- |
| `devtest/model.py` | v2 pydantic 模型：规则集、规则、匹配、trigger、步骤与动作、片段、启动配置 |
| `devtest/yamlio.py` | 重复 key 拒绝、大小限制、pydantic 错误路径 → 文件行号 |
| `devtest/loader.py` | `/data` 目录布局、`use:` 片段展开与字段覆盖、规则集合并 |
| `devtest/plan.py` | 冻结执行计划、规则内容哈希 |
| `devtest/bodymatch.py` | body 的 contains / regex（Rust regex）/ JSONPath 子集 |
| `devtest/engine.py` | 计数、window/start_at/every_nth/probability、步骤选择、explain、换计划时迁移计数 |
| `devtest/effects.py` | 对 HTTPFlow 的同步改写：header、patch_json、malform、truncate、redirect、respond |
| `devtest/mitm_compat.py` | mitmproxy 内部结构自检、限速写端、真实 RST |
| `devtest/reqlog.py` | requests.log JSON 行、10MB×10 滚动、敏感 header 遮盖、body 截断与 base64 |
| `devtest/control.py` | 进程内 Unix socket：/health /state /reset /reload |
| `devtest/addon.py` + `addons/fault.py` | mitmproxy 插件入口：加载、热加载、钩子 |
| `devtest/verify.py` | 基于 requests.log 的验收（次数、状态序列、最小间隔、起点） |
| `devtest/cli.py` | `devtest validate / explain / verify / migrate / command` |
| `devtest/procman.py` | 启动配置 → mitmdump 命令、端口池检查、启停、孤儿清理 |
| `devtest/ui/` | aiohttp 后端 + 原生 JS 前端，七个页面 |

## 小块

| # | 内容 | 验收 |
| --- | --- | --- |
| S1 | 模型、YAML 读取与错误定位、片段展开、加载 `/data` | 配置单测：合法/非法、覆盖、OR 片段、错误行号 |
| S2 | 执行计划与 Engine：求值顺序、修饰叠加、终结取第一、trigger 全部字段、确定性抽样、explain、计数迁移 | 纯单测（假时钟），覆盖 spec §3.3 与 §5 |
| S3 | 插件请求/响应动作、mitm_compat、热加载 | mitmdump 子进程集成测试：每个动作、真实 RST、慢发、截断、反向+正向+HTTPS、热加载 |
| S4 | 请求日志与 mitmdump 日志落盘、滚动、遮盖；控制 socket | 滚动边界、遮盖、截断、socket 端点 |
| S5 | CLI：validate / explain / verify / migrate / command | 真实子进程退出码；v1 示例目录迁移后可加载 |
| S6 | 预置片段与启动配置；进程管理 | 全部预设片段在 mitmdump 下跑通；多配置并行启停、端口冲突、SIGTERM→SIGKILL |
| S7 | UI 后端 API + SSE | aiohttp 测试客户端覆盖全部端点 |
| S8 | UI 前端七个页面 | 浏览器走查记录（需要浏览器时另行询问是否安装） |
| S9 | Dockerfile、compose、文档重写、删除旧运行时 | 镜像构建并在容器内启动；完整 check |
