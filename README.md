# mitmdump-devtest

给开发测试用的故障注入代理：标准 `mitmdump` 加一个插件，按 YAML 规则对匹配的请求制造超时、4xx/5xx、断开、慢响应、坏 JSON 等错误，用来检查调用方的重试和错误处理。未命中规则的请求原样转发。

- 反向代理（把客户端的 base URL 换成代理端口）和正向代理（客户端设 `HTTP_PROXY`）都支持，一个配置里可以同时开多个。
- 规则可组合：规则列表 → 规则 → 步骤序列，常用的匹配、故障和组合做成了预设，用 `use:` 引用。
- 自带网页界面：启停代理，从请求一步建规则，实时看每个请求被注入了什么，检查本轮结果，看日志。
- mitmdump 的日志只写文件，按 10 MB 滚动保留 10 个。

## 用 Docker 运行

前提：Docker 或 OrbStack 在运行。

```bash
mkdir -p data
docker compose up --build
```

打开 <http://127.0.0.1:8000>。数据放在当前目录的 `./data`（规则、配置、日志、mitmproxy 的 CA）。UI 和代理端口池 18000–18099 只绑定宿主机的 127.0.0.1。

容器里以 UID 1000 运行，所以先自己建好 `data` 目录（不建的话 Linux 上 Docker 会以 root 身份创建，容器写不进去）。Linux 上如果你的 UID 不是 1000，再执行 `sudo chown 1000 data`；macOS 不需要。

不用 compose 时：

```bash
docker build -t mitmdump-devtest .
docker run --init --rm -p 127.0.0.1:8000:8000 -p 127.0.0.1:18000-18099:18000-18099 \
  -v "$PWD/data:/data" mitmdump-devtest
```

`--init`（compose 里是 `init: true`）不要省：它转发停止信号并回收残留进程。

## 第一次使用

下面做一个最常见的测试：让 `POST /v1/orders` 前 2 次超时、之后放行，看客户端会不会重试。全程只用「请求」和「代理」两页。

1. 打开 **代理** 页，点「新建代理」，选「改 Base URL（反向代理）」，填真实服务的地址（例如 `https://api.mycompany.com`），点「创建」。名称和端口会自动填好，新代理会成为当前代理。点这一行的「启动」。
2. 把客户端的 Base URL 改成这一行显示的地址（例如 `http://127.0.0.1:18001`）。客户端发一次请求，会经代理转到真实服务。
   - 不想改 Base URL 时，选「设置 HTTP 代理（正向代理）」，在客户端设 `HTTP_PROXY`。访问 HTTPS 还要信任代理的 CA，创建后这一行会给出下载链接。
3. 打开 **请求** 页，刚才的请求在表里。点这一行的「从请求创建规则」，故障选「超时」，什么时候选「前 N 次」并填 2，点「保存规则并开始本轮」。页面顶部会出现一句话说明这条规则，例如「POST /v1/orders：前 2 次超时，之后放行」。
4. 客户端再发请求。表格的「注入」列显示每个请求被做了什么（超时 · 第 1 次、超时 · 第 2 次、放行），本轮面板逐次对照预期。
5. 点「检查本轮」看是否通过。需要按别的次数、结果或间隔检查时，展开本轮面板下方的「自定义检查」，那里也能复制等价的命令放进 CI。想从头再测，点「重新开始本轮」。

更复杂的规则（多个条件、随机、按请求头分别计数、改响应体等）在 **规则** 页用表单编辑，每条规则顶部有一句中文摘要。常用的匹配、故障和组合在 **预设** 页。

## 不用 Docker

需要 Python 3.12 和 [uv](https://docs.astral.sh/uv/)：

```bash
uv sync --locked
uv run devtest ui --data ./data          # 网页界面，http://127.0.0.1:8000
uv run devtest command orders --data ./data   # 打印某个配置的 mitmdump 命令
```

也可以不开界面，直接运行 `devtest command` 打印出来的 mitmdump 命令。

## 文档

- [使用说明](docs/usage.md)：配置、网页界面、命令行、验收、日志、从 v1 迁移、已知限制
- [规则参考](docs/rules.md)：匹配条件、次数与时间、动作、片段
- [客户端接入](docs/clients.md)：常用命令、信任 CA（各平台）
- [开发说明](docs/development.md)：目录结构、测试、检查
- [v2 设计](docs/specs/2026-12-12-devtest-v2-design.md)

只用于开发测试。代理会看到并记录经过它的请求，请不要让它处理生产流量。
