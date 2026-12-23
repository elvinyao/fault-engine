# mitmdump-devtest v2 Spec：可组合的故障注入代理

状态：草案，待确认（2026-12-12）
修订：2026-12-12 §8 改为引导式工作台（决策 14）；配置页保持一行一个配置
修订：2026-12-13 易用性修订（决策 14 修改，新增决策 15–22）：§8 重写，新增 §8.1 用语表、§8.2 场景句、§8.4 规则表单；页面由 7 个减为 5 个；新增里程碑 M5。规则模型（§3–§6）不变
修订：2026-12-23 按评审修正：客户端先断开时立刻写日志（`client_left`）；没有规则要改的响应边收边发；`slow_body` 只对正文限速；`verify` 增加 `--settle`；新建代理遇到同名规则列表时先问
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
| 8 | 规则编辑 | 表单卡片拼装，可拖动排序，可切 YAML 原文（2026-12-13 起表单形式见决策 16） |
| 9 | 生效 | 保存即热加载；改过的规则计数清零，未改的保留 |
| 10 | UI 访问 | 只绑本机 127.0.0.1，无登录 |
| 11 | 日志 | 只写文件，按大小滚动 10MB × 10 个；记录 header 和 body（各截断 4KB） |
| 12 | 启动配置 | 可同时运行多个，每个是独立 mitmdump 进程，独立端口与日志 |
| 13 | 旧控制台分支 | 不合并；新 UI 重写，借鉴其“实时请求”和“验收”设计 |
| 14 | UI 形态 | 工作台：请求、代理为主流程页，规则、预设、日志在导航分隔线之后。所有页面不放副标题、步骤条和说明段落，靠布局表达；但每个输入框必须有短标签（2026-12-13 第二次修改，见 §8） |
| 15 | 主流程的故障种类 | 「从请求创建规则」的场景句可选故障类型（状态码、超时、断开、慢响应、截断、坏数据、重定向）和次数模式（前 N 次、第 N 次起、每 N 次、持续 N 秒、一直），见 §8.2。常见错误不进高级页就能做 |
| 16 | 规则表单 | 每种动作、匹配条件和触发条件用固定的中文表单，字段齐全、带单位和默认值；每条规则顶部一句中文摘要。英文键名、`use:`、`after_sequence` 等原词只在 YAML 视图出现，见 §8.4 |
| 17 | 概念收敛 | 用户默认只接触「代理」「规则」「请求」三个概念：一个代理自带一份规则列表（模型上仍是同名规则集，界面不显示）。规则集、范围（scope）、阶段（phase）、片段引用收进规则卡片的「更多选项」。片段在界面上叫「预设」，出现在动作和匹配的下拉里；去掉拖拽面板和「脚本」页；「验收」页并入请求页 |
| 18 | 统一用语 | 界面用词以 §8.1 用语表为准；同一个东西只有一个叫法，按钮文字与它打开的页面同名；「高级」只指导航里的分组 |
| 19 | 请求表显示注入结果 | 请求表增加「注入」列，用中文写出本次实际生效的故障（含修饰类：延迟、慢发、截断、坏数据），未注入写「放行」；状态列中的 `timeout`/`reset`/`closed` 改为中文 |
| 20 | 新建代理 | 三个中文选项代替英文模板 id：「改 Base URL（反向代理）」「设置 HTTP 代理（正向代理）」「只记录不注入」；名称和端口有默认值，只必填上游地址（反向时） |
| 21 | 入门文档 | README「第一次使用」按 §8 的工作台流程重写（M5），不再描述在规则页拖片段 |
| 22 | 检查结果 | 「检查本轮」只用请求页的本轮面板完成，字段用中文；等价 CLI 命令放在折叠区。原「验收」页的任意条件检查改为本轮面板中的「自定义检查」折叠区 |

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
/data/snippets/combo/*.yaml     预设组合片段
                                三种都可以再分子文件夹（最多 3 层），引用为 action/<文件夹>/<名>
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

总原则：引导式工作台。主流程按「连接应用 → 从请求创建规则 → 检查本轮」组织。新用户在主流程里就能做出常见的各种错误（决策 15），只有组合多条规则、按内容匹配等才需要进高级页。

- 所有页面（包括主流程页）不放副标题、步骤条和说明段落，靠布局、图标和位置表达含义。只用按钮上能看懂的词；纯图标按钮（复制、展开、上移、下移、删除）带悬停提示和屏幕阅读器文字。
- 每个输入框、下拉和开关都有短标签，数值带单位（决策 14）。「不放说明」不等于「不放标签」。
- 视觉：中性底色加一种强调色（靛蓝），深浅两套主题；圆角卡片、细边框、轻阴影；数字和代码用等宽字体。
- 各页状态都用位置、颜色和图标表示；空状态只给一个主操作按钮。
- 界面上不出现英文键名、片段路径（如 `action/503-retry-after`）和内部状态词（如 `repeat_last`、`timeout`、`reset`）；它们只在 YAML 视图、日志原文和 CLI 命令里出现。

工作台：顶部「当前代理」选择器贯穿请求、规则和日志，选择保存在浏览器中，刷新后保留。左侧导航为图标加文字：先列「请求」「代理」，一条分隔线之后是「规则」「预设」「日志」，不再有「高级」标题。选择器前的圆点表示代理状态（悬停显示文字）。

内置演示：「体验本地演示」创建并启动专用代理 `devtest-demo`，上游是 UI 自带的模拟订单 `/demo/orders`。「发送测试请求」只在演示代理中出现，只请求这个地址，不重放捕获的请求。

### 8.1 用语表

界面只用前三列的词（中文、日语、英语，见 §8.5）。「模型 / YAML」列是模型和 YAML 中的名称，只在 YAML 视图、文档和 CLI 中出现。

| 界面用词 | 日本語 | English | 模型 / YAML | 说明 |
| --- | --- | --- | --- | --- |
| 代理 | プロキシ | Proxies / proxy | 启动配置 profile | 「新建代理」「启动」「停止」「当前代理」。不再叫「配置」「连接」 |
| 规则 | ルール | Rules / rule | rule | 一个代理的规则列表；规则集 ruleset 只在「更多选项」里出现 |
| 匹配 | 一致条件 | Match | match | 「哪些请求」 |
| 故障 | 障害 | Fault | action（终结类和修饰类） | 「做什么」。passthrough 叫「放行」（通過 / Pass through） |
| 什么时候 | いつ | When | trigger + repeat + after_sequence | 次数模式，见 §8.2 |
| 预设 | プリセット | Presets | snippet | 片段库页改名「预设」 |
| 按谁计数 | カウント単位 | Count by | scope | 「全部请求一起计数 / 按请求头 X 分开计数 / 按客户端 IP 分开计数」 |
| 在响应后注入 | レスポンスの後で注入 | Inject after the response | phase: response | 规则卡片「更多选项」里的开关 |
| 本轮 | 今回のラウンド | This round | run | 一次「开始 → 发请求 → 检查」 |
| 重新开始本轮 | ラウンドをやり直す | Restart round | 重置计数 + 新的本轮起点 | 原「重测」「开始重测」合并为这一个按钮 |
| 检查本轮 | 今回のラウンドを確認 | Check this round | verify | 原「验收本轮」「验收」合并 |
| 计数 | カウント | Counters | counter | 「已调用 N 次，下一次：返回 503」 |

故障与结果的中文名：返回状态码、超时（挂起 N 秒后断开）、断开（连接重置）、断开（正常关闭）、延迟、慢响应、截断、坏 JSON、空响应、错误的内容类型、改写 JSON 字段、重定向、循环重定向、放行。请求表、计数、摘要和场景句使用同一套名称。

日语和英语对应：ステータスコードを返す / Return a status code、タイムアウト / Timeout、切断 / Disconnect、遅いレスポンス / Slow response、壊れた JSON / Broken JSON、空のボディ / Empty body、誤った Content-Type / Wrong content type、JSON フィールドを書き換え / Rewrite JSON fields、リダイレクト / Redirect、ループするリダイレクト / Redirect loop、通過 / Pass through。完整的三语对照在 `src/devtest/ui/static/messages.js`，以那里为准。

### 8.2 场景句（主流程建规则）

请求页每行「从请求创建规则」（或「手动配置场景」）打开一句话：

> **【方法】【路径】** 的请求，**【次数模式】** **【故障】**，之后放行，预期上游返回 **【状态码】**。

- 方法和路径从请求带入（不带 header 和 body），可改为「路径前缀」（`/v1/orders*`）。
- 故障下拉（每项只问一两个参数，带默认值和单位）：

| 选项 | 参数（默认） | 生成的步骤 |
| --- | --- | --- |
| 返回状态码 | 状态码（503）；可选预设：400/401/403/404/409/422/429/500/502/503/504 | `respond` 或对应预设 |
| 超时 | 挂起秒数（30） | `timeout` |
| 断开连接 | 无 | `disconnect: reset` |
| 慢响应 | 先等待秒数（3） | `delay_before` |
| 很慢地发送正文 | 每秒字节数（1024） | `slow_body` |
| 只发一半正文 | 无 | 预设 `truncate-half` |
| 坏 JSON | 坏 JSON / 空正文 / 返回 HTML | `malform` |
| 循环重定向 | 无 | 预设 `redirect-loop` |

- 次数模式下拉：

| 选项 | 参数 | 生成 |
| --- | --- | --- |
| 前 N 次 | N（2） | `repeat: N`，`after_sequence: passthrough` |
| 第 N 次起一直 | N（3） | `trigger.start_at: N`，`after_sequence: repeat_last` |
| 每 N 次一次 | N（3） | `trigger.every_nth: N`，`after_sequence: repeat_last` |
| 持续 N 秒 | 秒数（30） | `trigger.window: {fail_for: Ns, then: recover}`，`after_sequence: repeat_last` |
| 一直 | 无 | `after_sequence: repeat_last` |
| 随机 N% | 百分比（25） | `trigger.probability`，`after_sequence: repeat_last` |

- 「之后放行，预期上游返回【状态码】」只在「前 N 次」时出现；其他模式的预期写成序列（如「每 3 次：放行、放行、超时」），本轮面板按这个序列比较。
- 「再加一步」链接：在句子后追加一步「然后【次数】【故障】」，最多 3 步，覆盖「503 两次后超时一次」这类组合。超过 3 步或需要修饰叠加时，用「在高级规则中编辑」。
- 保存后生成一条规则，放在该代理规则列表最前，并开始本轮。
- 句子只改写它能完整表达的规则；在规则页加过匹配条件、计数方式或叠加动作的规则不被改写，显示「这条规则已在规则页细化」并给出跳转链接。

### 8.3 页面

1. **请求**（主流程）：
   - 实时表格：时间、方法、路径、注入、状态、耗时。「注入」列用 §8.1 的中文名写出本次实际生效的故障和规则序号（如「503 · 第 1 次」「超时」「慢响应 3 秒」「放行」），按故障类别着色；悬停显示规则名。状态列只放 HTTP 状态码，没有响应时写「无响应」。
   - 点一行展开看 header、body 和「为什么」：命中的规则、计数、未生效的修饰及原因（explain 结果的中文版）。
   - 每行「从请求创建规则」，见 §8.2。
   - 本轮面板：每次请求一个小方块（第几次、预期故障、实际结果 ✓ 或 ✗ 加实际结果），按颜色区分待发、符合、不符合；下一次请求的预测、「检查本轮」和「重新开始本轮」（重置该规则所有计数范围）。检查按本轮起点、方法和路径筛选，不要求请求命中规则。本轮有请求由其他规则处理时，用提示代替预测。
   - 本轮面板底部折叠区「自定义检查」：次数、状态序列、最小间隔、规则名，以及可复制的等价 CLI 命令（原验收页）。
   - 表格标题栏里放过滤：按规则、注入类型、状态过滤，暂停接收。计数放在折叠区「计数」，列出每条规则的已调用次数和下一次故障，可单个或全部重置。页面内不再出现「高级」字样。
2. **代理**（主流程）：
   - 列表一行一个代理：状态点、名称、端口、启动/停止。当前代理用强调色边框表示（不写「当前」字样），并显示客户端怎么连（地址、可复制的 curl 命令、需要时的 CA 下载图标）；其他行可「设为当前」。
   - 行内「规则（N 条）」链接到规则页，「编辑 YAML」展开 YAML 编辑和容器内启动命令（可复制）。不再叫「高级设置」。
   - 「新建代理」三选一（决策 20），每个选项用一条小流向图（App → devtest → API）代替说明文字：
     - **改 Base URL（反向代理）**：填一个或多个上游地址，名称默认取上游域名，端口自动分配。
     - **设置 HTTP 代理（正向代理）**：无必填项；HTTPS 的 CA 下载放在创建后的连接说明里。
     - **只记录不注入**：反向，填上游地址；不建规则列表。
   - 创建时自动建同名规则集并关联（界面不显示规则集）；创建后自动设为当前代理并提示「启动」。
3. **规则**（高级）：
   - 默认显示当前代理的规则列表，不显示规则集栏。代理关联多个规则集时，列表按规则集分组，组标题只显示名称；「查看全部规则集」与新建规则集收在页底。
   - 每条规则一张卡片：顶部开关、规则名（可编辑，默认「规则 N」）和一句中文摘要（如「POST /v1/orders*：第 3 次起，每次先等 2 秒再返回 503」），可折叠为只剩摘要一行。被前面规则遮住时摘要后标「不会生效」并说明被哪条遮住。
   - 卡片展开为三栏：「哪些请求」｜「什么时候」｜「做什么」，各栏表单见 §8.4。
   - 「更多选项」：按谁计数、在响应后注入、所属规则集、引用的匹配预设。
   - 顶部切换「表单 / YAML」。保存即校验，错误就地标红并定位到字段，错误信息用中文写出字段名。
4. **预设**（高级）：匹配、故障、组合三栏，每个预设显示中文名和一行摘要（同规则摘要的写法），点开看内容，可「复制为新预设」。原「脚本」页取消：`fault.py` 源码和预设原文在本页的「查看原文」里只读显示。
5. **日志**（高级）：选择代理后 tail 当前文件（跟随/暂停、关键字搜索），下方列出已滚动的历史文件可下载。

### 8.4 规则表单

表单字段与 §4–§6 一一对应，但用固定控件，不用自由键值编辑：

- **哪些请求**：方法（多选）、路径（下拉：精确 / 前缀 / 正则 + 输入框）、主机（正向代理时显示）、端口（多模式时显示）。「+ 条件」下拉列出：查询参数、请求头、请求正文（包含 / 正则 / JSON 字段等于）、响应状态、响应正文（后两项只在「在响应后注入」开启时出现）。多个条件之间写「并且」，「+ 或」增加一组。
- **什么时候**：与 §8.2 相同的次数模式下拉，另加「从第 N 次起」「随机种子」的输入；每个字段带单位（次、秒、%）。
- **做什么**：步骤横向排列，每步是一个故障下拉（§8.1 的中文名，下拉内第二组是故障预设），选中后只显示该故障的参数，参数全部列出、带默认值和单位；「+ 叠加」在同一步加修饰（延迟、改请求头、慢发等）。每步可设「重复 N 次」。步骤末尾「之后：放行 / 停在最后一步 / 从头循环」。
- 步骤可拖动或用上移、下移排序；预设通过下拉添加，不使用拖拽面板。
- 切换故障类型时保留同名参数（如秒数），其余参数换成新故障的默认值。

### 8.5 界面语言与使用例子

- 界面有日语、英语、中文三种，默认日语。工作台右上角的下拉切换，选择保存在浏览器（localStorage `devtest.lang`），切换后页面重新载入；有未保存的修改时先确认。
- 不加构建步骤：`static/i18n.js` 提供 `t()`，以中文原文为键，`static/messages.js` 存日语和英语。测试检查每个键都有日语和英语、占位符一致、界面代码里没有漏翻的中文。
- 服务器返回的常见错误（文件被改动、名称不合法、日志不存在等）在浏览器里按模式翻译；YAML 校验的细节信息可能仍是英文原文。
- 请求页有「例子」区（没有进行中的本轮时展开）：重试 503、慢响应、超时后放行。每个例子是一张卡片：标题、可复制的 curl 命令、应该看到的结果（几行要点）和「套用」按钮，不写步骤说明。演示代理里用 `/demo/orders`，其它代理里用 httpbin 的 `/get`。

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
- 新建反向代理时名称默认取第一个上游的域名（如 `api-example-com`），重名时加序号。
- 场景句的「再加一步」最多 3 步，更复杂的组合在规则页做。
- 预设的中文名和摘要写在预设文件里（新增 `title` 字段），内置预设全部补齐。

## 13. 里程碑

| 阶段 | 内容 | 完成标准 |
| --- | --- | --- |
| M0 | 技术验证 §11 | 结论写入本文档 |
| M1 | v2 规则模型、插件 `fault.py`、日志、热加载、CLI（validate/explain/verify/migrate） | 单测 + 用 mitmdump 直接跑通全部预设片段 |
| M2 | 进程管理、启动配置、Unix socket、docker-compose | 多配置并行启停，端口冲突检查 |
| M3 | Web UI 七个页面（2026-12-13 起按 M5 收为五个） | 浏览器走查记录 |
| M4 | 文档、预置配置、常用命令模式 | README 按新用法重写 |
| M5 | 易用性修订（决策 14–22）：用语表、场景句的故障类型和次数模式、请求表「注入」列、规则固定表单与摘要、新建代理三选一、页面合并为五个、README「第一次使用」重写 | 新用户按 README 从零开始，不进高级页做出「前 2 次超时、之后放行」并检查通过；浏览器走查记录；界面上搜不到英文键名（YAML 视图、日志原文、CLI 命令除外） |

### 13.1 与当前实现的差距（M5 待办，2026-12-13 按 `6fbbbdd` 代码走查）

| # | 当前实现 | 要改成 |
| --- | --- | --- |
| 1 | 场景句只生成 `respond` + `repeat`（`showRecipe`、`retrySentence`） | §8.2 故障下拉 + 次数模式 + 再加一步 |
| 2 | 规则卡片用通用键值编辑（`kvEditor`），动作参数只提示 `repeat`；`phase`、`scope`、`trigger` 键名为英文 | §8.4 固定表单 + 规则摘要 |
| 3 | 新建配置会建同名规则集，规则页有规则集栏和拖拽片段面板；另有脚本页、验收页 | 决策 17：规则集和片段收起，页面合并为五个 |
| 4 | 「配置」「连接页面」「连接设置」混用；「高级」出现在导航、配置行和请求页两处 | §8.1 用语表 |
| 5 | 请求表只有「规则」列；状态列显示 `timeout`/`reset`/`closed`；慢发、截断、坏数据时状态是 200，看不出注入了什么 | 决策 19「注入」列 |
| 6 | 新建配置下拉是 `reverse-single` 等模板 id | 决策 20 三选一 |
| 7 | README「第一次使用」描述在规则页拖片段 | 决策 21 |
| 8 | 验收页字段为 `scope`、ISO 时间等原词 | 决策 22 |
