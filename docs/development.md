# 开发说明

设计以 [规格](specs/2026-12-12-devtest-v2-design.md) 为准。

## 代码结构

```
src/devtest/
  model.py       规则、片段、启动配置的数据模型和校验（pydantic）
  loader.py      数据目录、片段展开（use:）、读取规则集和配置
  patterns.py    不回溯的正则（Rust regex）和通配
  bodymatch.py   文本和 body 的匹配条件；jsonpath.py 是它用的 JSONPath 子集
  plan.py        编译好的只读执行计划，热加载时整个替换
  engine.py      计数、触发、选步骤、合成效果；全部同步，在 mitmproxy 事件循环里跑
  effects.py     对请求和响应的同步修改
  mitm_compat.py 依赖的 mitmproxy 内部结构（慢发、截断、TCP RST），启动时自检
  addon.py       mitmdump 插件：钩子、热加载、控制 socket、请求日志
  control.py     每个进程的控制 socket（Unix socket 上的小 HTTP 接口）
  reqlog.py      请求日志的写入、遮盖和滚动
  verify.py      验收
  launch.py      生成 mitmdump 命令
  procman.py     每个配置一个 mitmdump：端口检查、启停、孤儿清理
  templates.py   新建配置用的模板；presets/ 里是模板和自带片段
  migrate.py     v1 配置转 v2；v1/ 里只留读取 v1 配置的代码
  cli.py         命令行
  ui/            网页界面：app.py 是 HTTP 接口，store.py 读写数据目录，tail.py 跟随日志，
                 static/ 是不经构建的纯 JavaScript
addons/fault.py  给 mitmdump -s 用的入口（仍需能 import devtest，例如在 uv run 里）
```

## 运行环境

所有 Python 命令都通过 `.agent/run.sh` 在 Docker 里运行（Python 3.12，仓库挂在 `/workspace`），不在宿主机上直接跑：

```bash
bash .agent/run.sh uv sync --locked
bash .agent/run.sh uv run pytest tests/test_v2_engine.py -q
bash .agent/run.sh uv run ruff format .
bash .agent/run.sh --publish uv run devtest ui --data data --host 0.0.0.0 --listen-host 0.0.0.0
```

`--publish` 把 8000 和 18000–18099 端口发布到宿主机的 127.0.0.1。

## 检查

提交前跑完整检查：

```bash
bash .agent/run.sh bash .agent/check.sh
```

它依次做：锁文件检查、ruff format、ruff check、ty、pytest（带覆盖率）、打包，最后在干净环境里装 wheel 跑冒烟测试（`.agent/wheel_smoke.py`：启动界面，建配置，经代理发请求，确认注入生效）。

网页界面的 JavaScript 测试用 Node 自带的测试框架，不需要浏览器，也不需要装依赖。runner 镜像里没有 Node，在宿主机上跑（Node 20 以上）：

```bash
node --test tests/js/*.test.mjs
```

`tests/js/fakedom.mjs` 是一个很小的假 DOM，`pages.test.mjs` 用它驱动七个页面，包括保存时继续编辑、并发刷新这类竞态。

每次推送和每个 PR 都会在 GitHub Actions 里跑这些检查（`.github/workflows/ci.yml`）：上面的完整检查、Node 测试，以及构建镜像并经演示代理发一个请求。

测试约定：

- 文件名 `test_<区域>.py`，函数名 `test_<行为>`。行为改动要加回归测试。
- 真正的 TCP RST 断言（`ECONNRESET`）和「是否访问了上游」的断言要保留。
- 覆盖率含分支和子进程，不设最低比例。

## 构建镜像

```bash
docker compose build          # 或 docker build -t mitmdump-devtest .
```

镜像两段构建：第一段用 uv 按 `uv.lock` 装依赖，第二段只拷贝虚拟环境，以 UID 1000 的 `devtest` 用户运行。`.dockerignore` 只放进 `pyproject.toml`、`uv.lock` 和 `src/`。

## 升级 mitmproxy

版本锁定在 12.2.3。升级时先看 `mitm_compat.py` 顶部列出的内部结构是否还在，以及响应头是否仍然单独写一次（慢发靠它只对正文限速），再跑 `tests/test_v2_proxy.py`（真正起 mitmdump 测慢发、截断、RST），最后跑完整检查。
