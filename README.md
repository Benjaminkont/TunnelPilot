# TunnelPilot

macOS 上的本地隧道池控制台。已有 SSH 传输连接至同一远端 SOCKS 出口时，按业务分配新的 TCP 连接，维持热备，记录网络质量并展示接管过程。

- **调度**　AI 与普通池独立评分，按延迟、抖动、失败率、活跃连接和流量选择实例。故障时优先保障无健康容量的池，必要时共享或双向借用。
- **控制台**　十个页面，支持规则试算、容量预设、独立权重、批量预览、提交、历史版本恢复和实例管理。
- **诊断**　同步观察物理网关、外层 TCP、SOCKS 握手、站点首字节与调度事件。多条隧道共享出口，不能仅凭同一出口的探测判定官方服务故障。

## 运行隔离版本

需要 Python 3.12、uv 和可运行 Vite 7 的 Node.js。以下命令在仓库根目录执行。没有私有启动配置时服务只模拟调度，既不启动 SSH，也不改系统代理。

```sh
uv sync --frozen --python 3.12
npm --prefix frontend ci
npm --prefix frontend run build
runtime=$(mktemp -d /tmp/tp.XXXXXXXX)
.venv/bin/python -m backend core --runtime "$runtime" & core_pid=$!
.venv/bin/python -m backend monitor --runtime "$runtime" & monitor_pid=$!
.venv/bin/python -m backend api --runtime "$runtime" & api_pid=$!
.venv/bin/python -m tools.open_console "$runtime"
```

停止本次模拟进程，在同一终端执行以下命令。

```sh
kill "$api_pid" "$monitor_pid" "$core_pid"
```

## 验证

```sh
uv run --frozen python -W error -m unittest discover -v
uv run --frozen python -m tools.schedule_trial
# 可选，需安装 Chrome 并已启动上述服务
node frontend/smoke.mjs "$runtime"
# 可选，使用本机已有的 Mihomo 二进制和隔离配置
uv run --frozen python -m tools.probe "/Applications/Clash Verge.app/Contents/MacOS/verge-mihomo" --integrated
```

故障注入只使用回环测试后端。tools.compare 是独立的外网测量工具，需要显式提供两个端口，会产生匿名 HTTPS 与下载流量，常规测试不会启动它。

## 文档

- [工程路线](docs/plan.md) · [隔离与基线](docs/isolation.md)
- [应用识别实验](docs/m1.md) · [三进程接口说明](docs/m2.md)
- [部署、日常操作和回退](docs/operations.md) · [验收与性能记录](docs/acceptance.md)
- [一期双隧道参考实现](reference/README.md)

真实模式依赖已有 SSH、证书校验、远端 SOCKS 服务及本机适配配置。仓库不含这些私有材料。仅支持 SOCKS5 TCP CONNECT。现有 TCP 连接不能无损迁移，故障恢复时间针对新连接。
