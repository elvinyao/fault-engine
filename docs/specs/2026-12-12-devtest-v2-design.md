# mitmdump-devtest v2 Spec：可组合的故障注入代理

状态：草案，待确认（2026-12-12）
修订：2026-12-12 §8 改为引导式工作台（决策 14）；配置页保持一行一个配置
基线：main `72c106b`（Fault Engine，内嵌 mitmproxy 的反向代理）

## 0. 目标

不写代码，只在 Web UI 里点选，就能把某个网站或 API 代理起来，按 URL 和内容匹配请求，制造超时、4xx、5xx、慢速、截断、坏数据及它们的组合（连续 n 次、第 n 次起、每隔 n 次、一段时间内），用来检查调用方的错误处理。

重点依次为：预设小片段的可组合性、错误种类的多样性、使用的方便性。

不做（本版）：上游代理出网、跨规则状态机、HTTP/2/3 与 WebSocket 故障、DNS 和网络丢包、生产网关用途。

## 1. 已定决策

| # | 主题 | 决定 |
| --- | --- | --- |
| 1 | 底座 | 标准 `mitmdump` + 自有故障插件 `fault.py`。M0 验证：真实 TCP RST 可以保留（见 §11.1） |
| 2 | 组合 | 一个故障插件 + 规则文件。修饰类动作可叠加，终结类动作取第一条命中 |
| 3 | 代理模式 | 反向、正向（含 HTTPS 拦截）。不做上游代理 |
| 4 | 容器 | 单镜像：UI 兼进程管理，在容器内启停 mitmdump |
| 5 | 匹配 | 另加请求 body 匹配、真实响应匹配 |
| 6 | 新错误 | 慢速 body、截断/长度不符、坏 JSON/空 body/错 Content-Type、局部修改真实响应、3xx 与循环重定向 |
| 7 | 次数与时间 | 另加时间窗口、每隔 n 次。跨规则状态留到下一版 |
| 8 | 规则编辑 | 表单卡片拼装，可拖动排序，可切 YAML 原文 |
| 9 | 生效 | 保存即热加载；改过的规则计数清零，未改的保留 |
| 10 | UI 访问 | 只绑本机 127.0.0.1，无登录 |
| 11 | 日志 | 只写文件，按大小滚动 10MB × 10 个；记录 header 和 body（各截断 4KB） |
| 12 | 启动配置 | 可同时运行多个，每个是独立 mitmdump 进程，独立端口与日志 |
| 13 | 旧控制台分支 | 不合并；新 UI 重写，借鉴其“实时请求”和“验收”设计 |
| 14 | UI 形态 | 引导式工作台：请求、配置为主流程页，可有简短引导；其余五页为高级页，不放说明文字（见 §8） |

## 2. 架构

```
┌──────────────── 容器 devtest（单镜像）────────────────┐
│ devtest-ui (aiohttp)  :8000                            │
│   ├─ 进程管理：按启动配置 spawn / stop mitmdump         │
│   ├─ 读写 /data/rules, /data/profiles                  │
│   └─ 读 /data/logs，经控制 socket 查计数、重置           │
│                                                        │
│ mitmdump -s /app/addons/fault.py  (每个启动配置一个)     │
│   --set devtest_profile=/data/profiles/<name>.yaml     │
│   --mode reverse:https://api.example.com@18001          │
│   --mode regular@18010                                  │
│   └─ 控制 socket /run/devtest/<name>.sock               │
└────────────────────────────────────────────────────────┘
/data（挂载卷）: profiles/  rules/  snippets/  logs/  mitmproxy/（CA）
```

- 一个启动配置 = 一个 mitmdump 进程。一个进程内可同时开多个 `--mode`（多个反向站点 + 一个正向端口）。
- 插件 `fault.py` 是纯 mitmproxy addon，可脱离 UI 单独用：`mitmdump -s fault.py --set devtest_profile=...`。
- UI 与插件之间：规则文件（插件监视变更并热加载）+ 每进程一个 Unix socket（`GET /state`、`POST /reset`、`POST /reload`、`GET /health`）。不开放 TCP 管理端口。
- 实时请求：UI tail 该进程的请求日志文件，经 SSE 推给浏览器。日志文件是唯一记录来源。
- 进程管理：UI 记录 PID 与状态（运行、已停止、异常退出 + 退出码），停止用 SIGTERM，10 秒后 SIGKILL。UI 重启时清理孤儿进程。默认不自动拉起。

### docker-compose

```yaml
services:
  devtest:
    build: .
    ports:
      - "127.0.0.1:8000:8000"           # UI
      - "127.0.0.1:18000-18099:18000-18099"  # 代理端口池
    volumes:
      - ./data:/data
```

- 代理端口池 18000–18099，启动配置的端口必须在池内，UI 启动前检查冲突。
- 所有映射只绑宿主机 127.0.0.1。

## 3. 规则模型

### 3.1 文件与组合

```
/data/rules/<ruleset>.yaml      规则集：一组规则，可被多个启动配置引用
/data/snippets/match/*.yaml     预设匹配片段
/data/snippets/action/*.yaml    预设动作片段（单步或多步序列）
/data/profiles/<name>.yaml      启动配置：模式 + 引用的规则集 + 日志选项
```

组合发生在三层：

1. 启动配置按顺序引用多个规则集（例如 `common-timeouts` + `orders-api`）。
2. 规则用 `use:` 引用片段，可在本地覆盖字段：`- use: action/503-retry-after` 或 `- use: action/503-retry-after, headers: {Retry-After: "5"}`。
3. 一个步骤可同时带修饰和终结（如“延迟 2 秒后返回 503”）。

### 3.2 规则结构

```yaml
version: 2
rules:
  - id: orders-flaky
    enabled: true
    match:
      host: "api.example.com"          # 正向代理时有意义；glob
      methods: [POST]
      path: "/v1/orders*"              # 前缀/通配；或 path_regex
      query: {debug: "1"}
      headers: {X-Tenant: {regex: "^t-"}}
      body: {json: {"$.user.id": 42}}  # 或 contains / regex
    scope: header:X-Test-Run-ID        # global | header:<名> | client_ip
    trigger:
      start_at: 3                      # 第 3 次起
      every_nth: 0                     # 0 表示不用
      probability: 1.0
      seed: 0
      window: {fail_for: 30s, then: recover}   # 可选，见 §5
    sequence:
      - {use: action/503-retry-after, repeat: 2}
      - {action: timeout, seconds: 10}
      - {action: passthrough}
    after_sequence: passthrough        # passthrough | repeat_last | cycle
```

响应阶段规则（先转发到真实网站，再按响应决定）：

```yaml
  - id: real-200-to-500
    phase: response
    match:
      path: /v1/status
      response: {status: [200], body: {contains: "ok"}}
    sequence:
      - {action: respond, status: 500, json_body: {error: injected}}
```

### 3.3 求值顺序

请求阶段：
1. 按启动配置中规则集顺序、规则集内文件顺序，找出所有 `enabled` 且匹配的规则，各自计数 +1。
2. 每条命中规则按计数和 trigger 选出本次步骤（未抽中视为 passthrough）。
3. 修饰类效果全部叠加（多个延迟相加、header 修改依次应用）。
4. 终结类取第一条；没有则转发上游。

响应阶段：上游返回后，对 `phase: response` 规则做同样处理；匹配可用请求条件 + `response` 条件。修饰类（patch、慢发、截断、延迟）作用于真实响应；终结类替换整个响应或断开。

同一请求最多只有一个终结动作生效；UI 的规则列表对“被前面的终结规则遮住”的规则做标记。

## 4. 匹配条件

| 维度 | 写法 |
| --- | --- |
| host | glob，如 `*.example.com` |
| methods | 列表 |
| path | 精确、`*` 通配、`path_regex`（全匹配） |
| query | 键等于值；值可写 `{regex: ...}` |
| headers | 等于、`{contains}`、`{regex}`、`{absent: true}`，名称不区分大小写 |
| body | `{contains}`、`{regex}`、`{json: {<JSONPath>: <值>}}`；只看前 1MB |
| response.status | 列表或范围 `5xx` / `[200, 204]` |
| response.headers | 同 headers |
| response.body | 同 body |

多个维度之间是 AND。需要 OR 时写多条规则或引用多个匹配片段（片段列表视为 OR）。

## 5. 次数与时间

计数单位：每条规则 × 每个 scope 一个计数器。scope 为 `global`、`header:<名>`（缺 header 时视为 global，与现状不同，改为宽松）、`client_ip`。

| 字段 | 含义 |
| --- | --- |
| start_at | 从第 n 次起进入序列，之前透传 |
| repeat | 步骤重复次数（连续 n 次） |
| sequence + after_sequence | 多步组合；走完后透传、停在最后一步或循环 |
| every_nth | 每第 n 次触发一次，其余透传；与 sequence 合用时只在触发的那次推进序列 |
| probability + seed | 抽样；沿用现有确定性哈希，可重放 |
| window | `fail_for: 30s, then: recover`：从该 scope 第一次命中起 30 秒内生效，之后透传；`cycle: {on: 10s, off: 20s}`：周期性开关，用于熔断器半开测试 |

组合优先级：window 不在生效期 → 透传；否则看 start_at → every_nth → probability → 取序列步骤。

所有匹配的启用规则都计数；只有通过全部条件（被触发）的那次才推进序列。抽样未选中的那次按透传处理，不消耗序列步骤（v1 的 flaky 规则在抽样未中时也会推进，迁移后的行为会有差别）。

## 6. 动作目录

修饰类（可叠加）和终结类（取第一个）：

| 动作 | 类别 | 阶段 | 参数 |
| --- | --- | --- | --- |
| passthrough | — | 两者 | |
| delay_before | 修饰 | 请求 | seconds, jitter |
| delay_after | 修饰 | 响应 | seconds, jitter |
| set_header / remove_header | 修饰 | 两者 | name, value |
| patch_json | 修饰 | 响应 | `remove: [$.a]`、`set: {$.b: 1}`、`retype: {$.c: string}` |
| slow_body | 修饰 | 响应 | bytes_per_second, first_byte_delay |
| truncate | 修饰 | 响应 | after_bytes, mode: `close`（发完前断开）/ `length_mismatch`（声明长度大于实际） |
| malform | 修饰 | 响应 | `invalid_json`、`empty`、`wrong_content_type: text/html` |
| respond | 终结 | 两者 | status, headers, body / json_body / body_base64 |
| redirect | 终结 | 请求 | status 301/302/307/308, location；`loop: true` 指回自身 |
| timeout | 终结 | 请求 | seconds（挂起后断开） |
| disconnect | 终结 | 两者 | `mode: reset`（真实 RST，默认）/ `close`（普通断开），见 §11.1 |

`respond` 在请求阶段是不访问上游的假响应；在响应阶段是上游执行后替换（对应现有 `respond_after`）。

多条规则同时命中时，修饰按规则顺序叠加，终结取第一个。终结为 `timeout` / `disconnect` 时没有响应，响应类修饰全部不生效；为 `redirect` 时保留响应头和 delay_after，但改响应体的修饰（patch_json、slow_body、truncate、malform）不生效；为 `respond` 时全部生效。slow_body、truncate、malform 各只取第一个。未生效的修饰会写进日志和 explain 结果。

### 预设片段（首版随镜像提供）

匹配：`any`、`json-api`（Content-Type 为 JSON）、`writes`（POST/PUT/PATCH/DELETE）、`has-test-id`。

动作：`400-bad-request`、`401-unauthorized`、`403-forbidden`、`404-not-found`、`409-conflict`、`422-validation`、`429-retry-after`、`500-internal`、`502-bad-gateway`、`503-retry-after`、`504-gateway-timeout`、`hang-30s`、`slow-3s`、`slow-body-1kbps`、`truncate-half`、`invalid-json`、`empty-body`、`html-instead-of-json`、`drop-field`、`redirect-loop`、`disconnect`。

组合片段：`fail-twice-then-ok`（503×2 → 透传）、`429-then-ok`、`outage-30s`（窗口 30 秒全 503）、`every-3rd-500`、`flaky-25pct`、`slow-then-timeout`。

## 7. 启动配置与常用命令

```yaml
# /data/profiles/orders.yaml
name: orders
modes:
  - reverse: https://api.example.com
    port: 18001
  - forward: {}
    port: 18010
rulesets: [common, orders-api]
log:
  headers: true
  body: true
  body_limit: 4096
mitmdump_args: [--set, connection_strategy=lazy]   # 受白名单限制
```

UI 显示每个配置生成的完整命令，可复制到容器外单独运行。

首版预置：

| 配置 | 生成命令要点 |
| --- | --- |
| 反向代理单站 | `--mode reverse:<url>@18001` |
| 反向代理多站 | 多个 `--mode reverse:...@<port>` |
| 正向代理 HTTP | `--mode regular@18010`，客户端设 `HTTP_PROXY` |
| 正向代理 + HTTPS | 同上；UI 提供 CA 下载（`/ca.pem`、`/ca.cer`），附各平台信任命令 |
| 只记录不注入 | 不引用规则集，只写日志 |

文档另附常用命令模式（curl 经正向代理、`NODE_EXTRA_CA_CERTS`、`REQUESTS_CA_BUNDLE`、Java keytool 导入 CA、反向代理改 base URL）。

## 8. Web UI

总原则：引导式工作台。主流程按「连接应用 → 从请求创建规则 → 验收本轮」组织。

- 主流程页（请求、配置）可以有简短引导：页面标题、步骤条、每个区块至多一行说明、一个主操作按钮。说明只讲下一步做什么，不写宣传语，不重复控件已表达的内容。
- 高级页（规则、片段库、脚本、验收、日志）不放副标题和说明文字，靠布局表达含义。
- 各页状态都用位置、颜色和图标表示；空状态只给一个主操作按钮。

工作台：顶部「当前配置」选择器贯穿请求、规则和验收，选择保存在浏览器中，刷新后保留。左侧导航先列请求和配置，其余五页收在「高级」下。

内置演示：「体验本地演示」创建并启动专用配置 `devtest-demo`，上游是 UI 自带的模拟订单 `/demo/orders`。「发送测试请求」只在演示配置中出现，只请求这个地址，不重放捕获的请求。

页面（左侧导航）：

1. **请求**（主流程）：
   - 实时表格（时间、方法、路径、规则、状态、耗时），只显示当前配置；点一行展开看 header 和 body。
   - 每行可「从请求创建规则」：带入方法和路径（不带 header 和 body），打开一句话场景「前 N 次返回 状态码，之后放行，预期上游返回 状态码」。保存后生成一条规则（`respond` + `repeat: N`，`after_sequence: passthrough`），放在规则集最前，并开始本轮。
   - 本轮进度：预期与实际状态逐次对比、下一次请求的预测、「验收本轮」和「重测」（重置该规则所有 scope 的计数）。验收按本轮起点、方法和路径筛选，不要求请求命中规则。
   - 句子只改写它能完整表达的规则；在规则页加过条件、scope、trigger 或更多步骤的规则不被改写，改为提示到高级规则中修改。本轮有请求由其他规则处理时，用提示代替预测。
   - 高级区：按规则、状态过滤，可暂停；计数面板列出每条规则 × scope 的已调用次数和下一次动作，可单个或批量重置。
2. **配置**（主流程）：列表一行一个配置：名称、端口、状态点、启停按钮。当前配置有标记，并显示客户端连接方式（地址、可复制的 curl 命令、CA 下载）；其他行可「设为当前」。展开后显示 YAML 编辑和生成命令（可复制）。新建从预置模板开始。
3. **规则**（高级）：左栏规则集，默认只列当前配置引用的，可切换为全部；右栏规则卡片列表。卡片左右两区：匹配 | 序列。步骤用横向小卡片排列，可拖动或用上移、下移按钮排序；片段可从片段栏拖入或点击添加。卡片右上开关控制 enabled。顶部切换“表单 / YAML”。保存即校验，错误就地标红并定位到字段。
4. **片段库**（高级）：匹配、动作、组合三栏，点开可看内容，可复制为新片段。
5. **脚本**（高级）：只读查看 `fault.py` 及其模块源码、片段文件原文（语法高亮）。
6. **验收**（高级）：沿用现有 verify（次数、状态序列、最小间隔、起点），可从本轮带入条件，并显示等价 CLI 命令。
7. **日志**（高级）：选择配置后 tail 当前文件（跟随/暂停、关键字搜索），下方列出已滚动的历史文件可下载。

## 9. 日志

- 所有进程只写文件，不写 stdout（容器 stdout 只留启动失败信息）。
- 每个配置一个目录：`/data/logs/<profile>/`
  - `requests.log`：每个请求一行 JSON：ts、profile、mode、client、method、url、rule、step、actions、status、duration_ms、upstream_called、req_headers、req_body、resp_headers、resp_body。body 各截断 4KB（可在配置中改），二进制 body 以 base64 前缀标注。
  - `mitmdump.log`：mitmdump 自身的事件和错误。
- `ui.log`：UI 进程日志。
- 滚动：按大小 10MB，保留 10 个（`requests.log.1` … `.10`），每个文件独立滚动。用 Python `RotatingFileHandler`，由写入进程自己滚动。
- 敏感 header：`Authorization`、`Cookie`、`Set-Cookie`、`Proxy-Authorization` 默认只记前 6 个字符加 `…`（假设，见 §12）。

## 10. 热加载

- UI 保存规则集或片段后写入临时文件再原子 rename；插件监视文件变更，校验通过后原子替换执行计划，失败则保留旧计划并通过 socket 把错误返回 UI。
- 计数：以规则 id + 规则内容哈希为键。内容变了的规则计数清零；未变的保留；删除的规则计数丢弃。
- 启动配置本身（端口、模式）变更需要重启该进程，UI 在保存后提示重启按钮。

## 11. 与现有代码的关系与技术验证

保留并改造：`config.py`（模型扩展为 v2）、`matching.py`、`engine.py` 的决策逻辑与确定性抽样、`journal.py` 的 verify 逻辑、`local_commands.py` 的 validate/explain。

移除：`runtime.py`、`transport.py`（TCPBridge）、`http1_compat.py`、aiohttp 管理端口与 token 鉴权（改为 Unix socket）。

提供 `devtest migrate old.yaml` 把 v1 配置转为 v2 规则集 + 启动配置。

实现第一步先做技术验证（M0），结论写回本文档：

1. 一个 mitmdump 进程同时开多个 reverse + regular 模式，规则按 mode/端口区分。
2. `slow_body`：mitmproxy 的流式回调是同步的，需验证分块异步慢发是否可行；不行则退化为“首字节延迟 + 整体延迟”并在 UI 标注。
3. `truncate` 两种模式在 mitmproxy 中能否产生（长度不符可能被自动修正）。
4. `disconnect` 能否通过设置 SO_LINGER=0 拿到真正的 RST；拿不到则接受普通断开。
5. 热加载期间并发请求的一致性。

### 11.1 M0 结论（2026-12-12，mitmproxy 12.2.3，脚本 `spikes/m0/`）

运行：`bash .agent/run.sh uv run python spikes/m0/run_spike.py`。一个真实 mitmdump 子进程，两个 HTTP 上游、一个 HTTPS 上游，原始 socket 客户端。

| # | 项目 | 结果 | 对实现的影响 |
| --- | --- | --- | --- |
| 1 | 多模式 | 一个进程同开 2 个 `reverse` + 1 个 `regular`，各自转到正确上游。插件用 `flow.client_conn.proxy_mode.full_spec` 和监听端口区分 | 规则可加 `match.listener`（按端口）；日志记录 mode |
| 2 | slow_body | 可行，明文和 HTTPS 拦截都通过：首字节 0.5 秒，4000 字节按 2000 B/s 约 2 秒，body 完整；同一 keep-alive 连接的下一个响应不受影响 | 不经流式回调，而是在 response 钩子里临时包裹该客户端连接的写端（TLS 之下），只对紧随其后的一次同步写入限速 |
| 3 | truncate | `close`：声明 4000、发 2000 后 EOF；`length_mismatch`：声明 4000、发 2000 后连接保持，客户端超时。HTTPS 下相同 | mitmproxy 原样发送插件设定的 Content-Length，不会自动修正 |
| 4 | disconnect | 请求阶段和响应阶段、明文和 HTTPS 下，客户端都得到 `ECONNRESET`（errno 104）；请求阶段后端调用 0 次 | 决策 #1 不再需要降级。`timeout` 到时用普通断开（客户端看到 EOF） |
| 5 | 热加载 | 300 个并发请求（20 并行），规则文件被原子替换 85 次，0 个请求出现版本不一致或失败 | 每个请求开始时取一次计划快照；新计划整体替换引用；无效文件保留旧计划 |

2、3（close 模式）、4 用到 mitmproxy 内部结构：`proxyserver.connections[client_conn.id].transports[client].writer`。处理方式与现有 `http1_compat.py` 相同：锁定 mitmproxy==12.2.3，插件加载时自检这些属性，不符合就拒绝启动并说明原因，另有专门的兼容性测试。HTTP/2 会让同一连接上的所有流一起限速，因此启动配置默认 `http2=false`（本版不做 HTTP/2 故障）。

## 12. 假设（请确认或修改）

- 日志默认记 header 和 body，敏感 header 部分遮盖。
- scope header 缺失时按 global 计数（现状是报错 500）。
- 端口池 18000–18099，UI 端口 8000。
- UI 后端沿用 aiohttp，前端不引入构建工具（原生 JS + 少量 CSS），保持单镜像简单。
- 容器重启后不自动拉起之前运行的配置。

## 13. 里程碑

| 阶段 | 内容 | 完成标准 |
| --- | --- | --- |
| M0 | 技术验证 §11 | 结论写入本文档 |
| M1 | v2 规则模型、插件 `fault.py`、日志、热加载、CLI（validate/explain/verify/migrate） | 单测 + 用 mitmdump 直接跑通全部预设片段 |
| M2 | 进程管理、启动配置、Unix socket、docker-compose | 多配置并行启停，端口冲突检查 |
| M3 | Web UI 七个页面 | 浏览器走查记录 |
| M4 | 文档、预置配置、常用命令模式 | README 按新用法重写 |
