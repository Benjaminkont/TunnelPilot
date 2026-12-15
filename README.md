# TunnelPilot

macOS 本地隧道池管理与网络诊断项目。开发阶段，当前提供三进程模拟环境与隔离验证工具。不会安装系统服务、修改系统代理或接管现有连接。

## 本地运行

使用 uv 与 Python 3.12，在仓库根目录执行。

```sh
uv sync --frozen --python 3.12
uv run --frozen python -m unittest discover -v
```

实验只使用回环地址和临时端口。模拟后端仅连接测试进程自己创建的目标，不会转发到任意主机。

- [M2 三进程启动、接口与停止方式](docs/m2.md)
- [工程路线与验收要求](docs/plan.md)
- [隔离边界与回退](docs/isolation.md)

## M1 · 验证进程识别（可选）

macOS 已安装 Mihomo 时，可指定可信的本地可执行文件运行下列实验。脚本不下载程序、不使用活动配置。它会启动临时实例，并在完成后退出。

```sh
python3 -m tools.probe "/Applications/Clash Verge.app/Contents/MacOS/verge-mihomo"
```

[实验方法、结果与局限](docs/m1.md) · [分流策略](backend/routing/policy.py) · [测试用例](tests/test_policy.py)

本仓库尚未提供生产代理、控制台或安装程序。请勿用测试后端承载真实流量。

[一期双隧道参考实现与回归边界](reference/README.md)
