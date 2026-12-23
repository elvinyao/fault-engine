# 规则参考

规则写在 `data/rules/<规则集>.yaml`，由启动配置（`data/profiles/<名>.yaml`）的 `rulesets:` 按顺序引用。网页界面的「规则」页可以用表单或直接编辑 YAML，两者保存的是同一个文件。保存后正在运行的代理会自动热加载；文件有错时保留旧规则，并把错误显示在界面上。

命令行检查：`devtest validate --data ./data`。

## 规则集的结构

```yaml
version: 2
rules:
  - id: orders-flaky              # 同一个启动配置用到的所有规则集里唯一；字母、数字、_ . -
    enabled: true
    phase: request                # request（默认）或 response
    match:
      methods: [POST]
      path: /v1/orders*
      headers: {X-Tenant: {regex: "^t-"}}
    scope: header:X-Test-Run-ID   # global（默认）、client_ip、header:<名>
    trigger:
      start_at: 3
    sequence:
      - {use: action/503-retry-after, repeat: 2}
      - {action: timeout, seconds: 10}
    after_sequence: passthrough   # passthrough | repeat_last | cycle
```

## 一个请求怎么处理

1. 按启动配置里规则集的顺序、文件里规则的顺序，找出所有启用且匹配的规则，每条在自己的 scope 下计数 +1。
2. 每条命中的规则按计数和 `trigger` 决定这次是否触发；触发了就取序列里当前这一步，没触发就当透传，不消耗序列。
3. 修饰类动作（延迟、改 header、改 JSON、慢发、截断、坏响应）全部叠加。
4. 终结类动作（`respond`、`redirect`、`timeout`、`disconnect`）只取第一个；没有终结动作就转发到上游。

同一个请求只有一个终结动作生效。后面的规则如果因此没起作用，「规则」页会在它的卡片上标出（◐），依据是最近 500 个请求的记录。

`phase: response` 的规则在上游返回之后再判断，匹配条件里可以加 `response`（状态、header、body），动作作用于真实响应。

## 匹配条件

`match` 里各项之间是「并且」。写成列表时是「或者」：

```yaml
match:
  - {path: /v1/orders, methods: [POST]}
  - use: match/writes           # 引用匹配片段，也可以和别的条件一起写
```

| 字段 | 写法 |
| --- | --- |
| `host` | 主机名 glob，如 `*.example.com`。正向代理时最有用 |
| `listener` | 客户端连到的代理端口列表，用来区分同一配置里的多个站点 |
| `methods` | 方法列表 |
| `path` | 精确路径，或带 `*` 的通配；不含查询串 |
| `path_regex` | 正则，整段匹配；与 `path` 二选一。只支持线性时间的正则（不支持前瞻、后顾、反向引用） |
| `query` | `{参数: 值}`；值可写 `{contains: ...}`、`{regex: ...}`、`{absent: true}` |
| `headers` | 同 `query`，名称不区分大小写 |
| `body` | `{contains: ...}`、`{regex: ...}` 或 `{json: {"$.user.id": 42}}`；只看前 1 MiB，自动解压 gzip/deflate/br/zstd |
| `response` | 只在 `phase: response` 用：`status`（`503`、`5xx` 或列表）、`headers`、`body` |

## 次数与时间

每条规则在每个 scope 下各有一个计数器。scope：

- `global`：所有请求共用一个计数器。
- `header:<名>`：按这个请求头的值分别计数，适合每次测试带一个独立的 ID（如 `X-Test-Run-ID`）。请求没带这个头时按 global 计数。不能用 `Authorization`、`Cookie` 这类头。
- `client_ip`：按客户端地址分别计数。

| 字段 | 含义 |
| --- | --- |
| `trigger.start_at` | 第 n 次起才进入序列，之前透传 |
| `trigger.every_nth` | 每第 n 次触发一次，其余透传；0 表示不用 |
| `trigger.probability` + `seed` | 按概率触发；同一个 seed 结果可重放 |
| `trigger.window` | `{fail_for: 30s}`：从这个 scope 第一次命中起 30 秒内生效，之后透传；`{cycle: {on: 10s, off: 20s}}`：周期开关 |
| 步骤的 `repeat` | 这一步连续用 n 次 |
| `after_sequence` | 序列走完后：`passthrough` 透传、`repeat_last` 停在最后一步、`cycle` 从头再来 |

判断顺序：不在 window 生效期 → 透传；然后依次看 `start_at`、`every_nth`、`probability`，都通过才取序列的下一步。时间可写数字秒或 `500ms`、`30s`、`2m`、`1h`，最长 1 小时。

「请求」页右侧显示每条规则每个 scope 的计数和下一次会做什么，可以单独或全部重置。改了内容的规则计数自动清零，没改的保留。

## 步骤与动作

一步可以是一个动作，也可以是多个动作的组合（最多一个终结动作）：

```yaml
sequence:
  - {action: respond, status: 503}
  - {repeat: 2, actions: [{action: delay_before, seconds: 2}, {action: respond, status: 500}]}
  - {use: action/slow-3s}
  - {use: action/503-retry-after, headers: {Retry-After: "5"}}   # 引用片段并覆盖字段
```

| 动作 | 类别 | 参数 |
| --- | --- | --- |
| `passthrough` | — | 不能和其他动作同一步 |
| `delay_before` | 修饰，仅请求阶段 | `seconds`、`jitter` |
| `delay_after` | 修饰 | `seconds`、`jitter` |
| `set_header` | 修饰 | `name`、`value`、`target: response`（默认）或 `request`（仅请求阶段） |
| `remove_header` | 修饰 | `name`、`target` |
| `patch_json` | 修饰 | `remove: [$.a]`、`set: {$.b: 1}`、`retype: {$.c: string}` |
| `slow_body` | 修饰 | `bytes_per_second`、`first_byte_delay`。只对正文限速，响应头立刻发出（设了 `first_byte_delay` 时等这么久再发） |
| `truncate` | 修饰 | `after_bytes` 或 `after_percent`；`mode: close`（发到一半断开，默认）或 `length_mismatch`（声明的长度大于实际，连接不断） |
| `malform` | 修饰 | `kind: invalid_json`、`empty` 或 `wrong_content_type`（可配 `content_type`） |
| `respond` | 终结 | `status`（200–599）、`headers`、`body` / `json_body` / `body_base64` 三选一 |
| `redirect` | 终结，仅请求阶段 | `status`（301/302/303/307/308）、`location` 或 `loop: true`（指回自己） |
| `timeout` | 终结，仅请求阶段 | `seconds`：挂起这么久后断开；客户端先断开时立刻结束 |
| `disconnect` | 终结 | `mode: reset`（真正的 TCP RST，默认）或 `close` |

请求阶段的 `respond` 不访问上游；响应阶段的 `respond` 是上游已经执行后替换响应。终结动作是 `timeout` 或 `disconnect` 时没有响应，响应类修饰都不生效；是 `redirect` 时改响应体的修饰不生效。没生效的修饰会写进日志和 `devtest explain` 的结果。

`Content-Length`、`Transfer-Encoding` 这些分帧用的头由代理管理，不能用 `set_header` 改；要制造长度不对，用 `truncate`。

## 片段

片段是可以复用的一小段 YAML，用 `use: <种类>/<名>` 引用：

- `match/`：一组匹配条件。
- `action/`：一个或多个步骤。
- `combo/`：整条规则的 `scope`、`trigger`、`sequence`、`after_sequence`，用在规则上：`- {id: x, match: {path: /a}, use: combo/fail-twice-then-ok}`。

自带的片段（界面上叫「预设」，在「预设」页可以看内容，复制成自己的再改）：

- 匹配：`any`、`json-api`、`writes`、`has-test-id`
- 动作：`400-bad-request`、`401-unauthorized`、`403-forbidden`、`404-not-found`、`409-conflict`、`422-validation`、`429-retry-after`、`500-internal`、`502-bad-gateway`、`503-retry-after`、`504-gateway-timeout`、`hang-30s`、`slow-3s`、`slow-body-1kbps`、`truncate-half`、`invalid-json`、`empty-body`、`html-instead-of-json`、`drop-field`、`redirect-loop`、`disconnect`
- 组合：`fail-twice-then-ok`、`429-then-ok`、`outage-30s`、`every-3rd-500`、`flaky-25pct`、`slow-then-timeout`

自己的片段放在 `data/snippets/<种类>/<名>.yaml`；和自带片段同名时用你的。

种类下面可以再建子文件夹来分类（最多 3 层），引用时把文件夹写进名字：

```
data/snippets/action/elvin/retry-503.yaml      → use: action/elvin/retry-503
data/snippets/combo/payments/slow/flaky.yaml   → use: combo/payments/slow/flaky
```

- 文件夹名和片段名一样，只能用字母、数字和 `_ . -`，以字母或数字开头，最长 64 个字符；文件夹名不能以 `.yaml` 结尾。
- 只有完整名字相同才算覆盖自带片段：`action/elvin/slow-3s` 不会替换自带的 `action/slow-3s`。
- 子文件夹里的片段改动也会被热重载。指向 `data/snippets` 以外的符号链接不会被读取。
- 「预设」页按文件夹分组显示；「复制为新预设」时名字里写 `文件夹/名`，会自动建文件夹；删掉文件夹里最后一个预设时，空文件夹也一起删掉。

## 查一个请求会得到什么

```bash
devtest explain orders /v1/orders --data ./data --method POST \
  --header 'X-Test-Run-ID: run-1' --ordinal 3
```

输出命中的规则、这一次的步骤和最终动作，不会真的发请求。
