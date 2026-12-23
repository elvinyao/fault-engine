# 使用说明

规则怎么写见 [rules.md](rules.md)，被测程序怎么接上代理见 [clients.md](clients.md)。

## 数据目录

所有东西都在一个数据目录里（容器里是 `/data`，compose 把它挂到宿主机的 `./data`）：

```
data/
  profiles/<名>.yaml                        启动配置
  rules/<规则集>.yaml                        规则
  snippets/{match,action,combo}/<名>.yaml   自己的片段
  snippets/{match,action,combo}/<文件夹>/<名>.yaml   可以再分子文件夹（最多 3 层）
  logs/<配置名>/                             每个配置的日志
  logs/ui.log                               网页界面自己的日志
  mitmproxy/                                mitmproxy 生成的 CA（拦截 HTTPS 用）
```

命令行默认的数据目录是 `$DEVTEST_DATA`，没设时是当前目录；都可以用 `--data` 指定。

## 启动配置

一个启动配置对应一个 mitmdump 进程，里面可以同时开多个反向站点和正向代理端口：

```yaml
name: orders
modes:
  - reverse: https://api.example.com   # 客户端把 base URL 换成 http://127.0.0.1:18001
    port: 18001
  - forward: {}                        # 客户端设 HTTP_PROXY=http://127.0.0.1:18010
    port: 18010
rulesets: [common, orders-api]         # 按顺序生效
log:
  headers: true
  body: true
  body_limit: 4096                     # 每个 body 最多记多少字节
mitmdump_args: [--set, connection_strategy=lazy]
```

- 端口必须在 18000–18099 之间，同一配置里不能重复。启动前会检查端口是否已被占用。从模板新建时，模板端口被别的配置用了就自动换一个空闲端口。
- `mitmdump_args` 只接受 `--set 键=值`，键限于 `anticache`、`anticomp`、`body_size_limit`、`connection_strategy`、`keep_host_header`、`ssl_insecure`、`stream_large_bodies`、`upstream_cert`、`validate_inbound_headers`。
- 改了端口、模式或 `mitmdump_args` 要重启这个配置（界面上显示 ⟳）。改规则不用重启，保存后立即生效。

界面上「新建代理」有三个选项：「改 Base URL（反向代理）」（1 个地址用模板 `reverse-single`，2 个用 `reverse-multi`）、「设置 HTTP 代理（正向代理）」（`forward-http`）和「只记录不注入」（`log-only`）。名称默认取上游的域名，端口自动分配。模板 `forward-https` 和 `forward-http` 一样，只是默认端口不同，界面上不单列。

## 网页界面

`devtest ui --data ./data` 启动，默认地址 <http://127.0.0.1:8000>。界面只回应 `localhost`、`127.0.0.1`、`::1` 这几个主机名，要用别的名字访问时加 `--allow-host <名>`。界面没有登录，所以只绑在本机。

界面上把一个配置叫做「代理」，把规则集叫做「规则列表」，把片段叫做「预设」。顶部的「当前代理」贯穿各页，并在刷新后保留。

在「请求」中，从一条请求创建规则：选故障类型（返回状态码、超时、断开、慢响应等）和什么时候（前 N 次、从第 N 次起、每 N 次一次、持续 N 秒、每次、随机 N%），页面顶部用一句话写出这条规则，例如「POST /v1/orders：前 2 次超时，之后放行」。新建的场景规则放在规则列表最前，先于同一请求的其他规则生效。表格的「注入」列显示每个请求被做了什么。本轮请求如果由其他规则处理，界面会提示，不再预测下一次结果。「检查本轮」默认按本轮起点、方法和路径筛选，不要求请求命中故障规则，因此也能看到恢复响应。「重新开始本轮」只会重置当前场景规则的计数（所有计数方式）。要按别的条件检查，展开「自定义检查」。

「体验本地演示」（在本轮面板的「更多」里）会启动专用的 `devtest-demo` 配置。「发送测试请求」只在演示中提供，每次通过该代理请求内置模拟订单。演示结果不代表真实应用的验证结果，不会重放捕获的请求。

| 页面 | 做什么 |
| --- | --- |
| 请求 | 当前代理的实时请求和详情，从请求创建规则，本轮对照和检查。表格上方可按规则、状态筛选和暂停；「计数」里看每条规则已调用几次、下一次会怎样，可重置；「自定义检查」填条件检查最近的请求，同时显示等价的命令 |
| 代理 | 一行一个代理：名称、端口、状态、启停，新建代理三选一。运行中的代理显示它实际在用的端口，保存了要重启才生效的修改时带 ⟳。新建时如果同名的规则列表里还有规则，会问是沿用还是从空规则开始（原来的规则列表保留）。当前代理显示客户端怎么连（地址、可复制的 curl 命令，正向代理还有 CA 下载）；其他行可「设为当前」。「编辑 YAML」里可改配置原文 |
| 规则 | 当前代理的规则，一条一张卡片：开关、规则名和一句中文摘要，展开是「哪些请求｜什么时候｜做什么」三栏表单，「更多选项」里有按谁计数、在响应后注入和组合预设。可切到 YAML。全部规则列表和新建规则列表在页底 |
| 预设 | 匹配、故障、组合三类。自带的只读，可复制成自己的再改；「查看插件原文」里是插件源码 |
| 日志 | 跟随或暂停、关键字搜索、下载已滚动的旧文件 |

除「请求」和「代理」外，其余三页收在导航的「高级」里。

关掉界面时，它启动的代理会一起停掉，下次启动时不会自动拉起。界面异常退出时代理可能留下来；用 `--run-dir` 指定一个固定目录时，下次启动会先清理它们，否则要自己停掉（表现为启动时提示端口已被占用）。

## 命令行

```bash
devtest validate                                   # 检查数据目录里的规则、配置、片段
devtest explain orders /v1/orders --method POST --ordinal 3   # 这个请求会得到什么
devtest command orders                             # 打印这个配置的 mitmdump 命令
devtest verify --profile orders --count 3 --statuses 503,503,200
devtest migrate scenarios.yaml --dry-run           # v1 配置转成 v2
devtest ui
```

退出码：0 成功，1 验收不通过，2 输入有误。

`devtest command` 生成的命令可以不经界面直接运行。默认只监听 127.0.0.1；在容器里运行时加 `--listen-host 0.0.0.0`。`--json` 输出参数数组，方便脚本调用。

## 验收

`verify` 读请求日志，检查一段时间内的请求是否符合预期：

```bash
devtest verify --profile orders --rule orders-flaky --scope header:run-1 \
  --since 2026-12-12T03:00Z --count 3 --statuses 503,503,200 --min-interval 0.5 --wait 10
```

- `--statuses` 可以写状态码，也可以写 `timeout`、`reset`、`closed`、`client_closed`、`error`。
- `--scope` 写 `global`、`header:<值>` 或 `ip:<地址>`。
- `--min-interval` 是相邻请求开始时间的最小间隔（秒），用来检查退避。只给这一项时至少要有 2 条请求才可能通过：没有重试就没有间隔可查。
- 请求结束时才写日志，所以刚发完就验收时加 `--wait`：在这段时间内反复检查，直到符合。
- 符合之后还要保持 `--settle` 秒才算通过，用来发现多出来的重试；带 `--wait` 时默认 3 秒。客户端的退避间隔更长时，把它设得比下一次重试的间隔大。预期 0 条请求（`--count 0`）时会看满整个 `--wait`。
- 结果里 `complete: false` 表示记录不全，这时即使数字对上也不算通过。`history_lost` 是最老的滚动文件已经被删，覆盖不到 `--since` 之前；`unreadable_lines` 是日志里有坏行。可以用 `--since` 缩小范围，或在每次测试开始时记下时间。

验收只能看到代理这一侧。客户端最终抛了什么异常、界面怎么提示，仍要在被测程序里断言。

## 日志

每个配置一个目录 `logs/<配置名>/`：

- `requests.log`：每个请求一行 JSON，有时间、方法、URL、命中的规则和步骤、动作、状态、结果、耗时、是否访问了上游，以及 header 和 body。超时、延迟期间客户端先断开的，断开时就写，并带 `client_left: true`。日志按请求结束的先后写，要按开始的先后看请以 `ts` 为准。路径里不是 UTF-8 的字节写成 `%93` 这样的形式。
- `mitmdump.log`：插件和 mitmdump 的事件和错误。
- `mitmdump.out`：mitmdump 自己的输出。它带 `-q` 运行，正常时这里是空的；启动失败的原因会写在这里，界面也会显示。

`requests.log`、`mitmdump.log` 和 `logs/ui.log` 到 10 MB 滚动，保留 10 个（`.1` 到 `.10`）；`mitmdump.out` 每次启动时清空重写。body 超过 `body_limit` 截断，不是 UTF-8 文本的 body 记成 `base64:...`。

## 从 v1 迁移

```bash
devtest migrate scenarios.yaml --dry-run          # 先看结果
devtest migrate scenarios.yaml --name orders      # 写入 rules/orders.yaml 和 profiles/orders.yaml
```

每个 v1 service 变成一个反向模式，端口从 `--first-port`（默认 18001）起依次分配。转换时会把和 v1 行为不同的地方逐条打印出来，主要有：

- v1 只让第一条匹配的规则生效；v2 让所有匹配的规则都计数，修饰叠加、终结取第一个。规则有重叠时会提示，需要人工看一下。
- 概率抽样没抽中的那次，v1 会推进序列，v2 不会；同一个 seed 抽中的请求也和 v1 不同。
- 缺少 scope header 的请求，v1 返回 400，v2 按 global 计数；scope header 现在会转发给上游。
- 响应阶段的计数、方法名大小写、重复 header、监听地址等细节，以转换时的提示为准。
- v1 的管理端口和 token 不再需要，转换时丢弃。

## 已知限制

- **日志遮盖有限**：只遮盖 `Authorization`、`Cookie`、`Set-Cookie`、`Proxy-Authorization`（保留前 6 个字符，12 个字符以内的整个换成 `…`）。其他 header、URL 查询串和 body 里的令牌原样记录。请用测试账号，或在配置里关掉 `log.headers`、`log.body`。
- **有些流量不进日志**：在请求钩子之前就被 mitmproxy 拒绝的请求、没有拦截的 CONNECT 隧道、关闭时还在慢发中的响应。
- **要改响应的请求会先收完整个响应**：命中了改响应的动作，或有可能命中的 `phase: response` 规则时，代理先收完上游的响应再处理，SSE 等流式响应在这时会等到上游结束才到客户端。其他请求边收边发，结束时才写日志。设了 `body_size_limit` 时全部先收完。
- **慢发在 TLS 之下限速**：HTTPS 时客户端按 TLS 记录收到数据，比明文更「一块一块」。自带的 `slow-body-1kbps` 是每秒 1 KiB。
- **不支持 HTTP/2 故障**：界面和 `devtest command` 启动的 mitmdump 都关闭了 HTTP/2。
- **mitmproxy 版本锁定 12.2.3**：插件用到 mitmproxy 的内部结构（真正的 TCP RST、慢发、截断），启动时自检，不符合就拒绝启动并说明原因。
- **Docker 镜像以 UID 1000 运行**：挂载的数据目录要让这个用户可写。
- 只用于开发测试。
