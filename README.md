# mitmdump-devtest

给开发测试用的故障注入代理：标准 `mitmdump` 加一个插件，按 YAML 规则对匹配的请求制造超时、4xx/5xx、断开、慢响应、坏 JSON 等错误，用来检查调用方的重试和错误处理。未命中规则的请求原样转发。

- 反向代理（把客户端的 base URL 换成代理端口）和正向代理（客户端设 `HTTP_PROXY`）都支持，一个配置里可以同时开多个。
- 规则可组合：规则集 → 规则 → 步骤序列，常用的匹配、动作和组合做成了片段，用 `use:` 引用。
- 自带网页界面：启停代理、编辑规则、实时看请求和计数、验收、看日志。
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

1. **配置** 页点「新建」，选模板 `reverse-single`，填配置名和真实网站地址（例如 `https://api.example.com`），点「创建」，再点这一行的 ▶ 启动。
2. 把客户端的 base URL 改成 `http://127.0.0.1:18001`（端口以配置里显示的为准，18001 被占用时会自动换），请求会经代理转到真实网站。
3. **规则** 页打开与配置同名的规则集，点「+ 规则」，把匹配里的 `path` 改成 `/v1/orders`。新规则自带一步「返回 503」，再从片段栏把 `action/503-retry-after` 拖进序列，变成两步。序列走完后默认透传。点「保存」即生效，不用重启代理。
4. 客户端再发请求，前两次得到 503，第三次正常。**请求** 页能看到每个请求命中的规则和动作，右侧计数可一键重置。
5. **验收** 页填「次数 3、状态 503,503,200」检查结果，也可以复制等价的命令放进 CI。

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
