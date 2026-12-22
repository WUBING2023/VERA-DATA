# 从第一次提问到核对自己的数据

[English](quickstart.md) · [返回首页](../README.zh-CN.md)

## 第一次打开

1. 下载 [Windows 64 位免安装包](https://github.com/WUBING2023/VERA-DATA/releases/download/v0.10.0/VERA-DATA-0.10.0-windows-x64.zip)，[核对 SHA-256](reproduction.md#check-a-download)。程序没有代码签名。如有设备策略限制，请先请管理员核验。
2. 将压缩包完整解压到本机短路径。进入 `Nexus` 文件夹，双击 `Nexus.exe`。浏览器会打开只允许本机访问的工作区。不要转发启动链接。
3. 看到「合成示例」后，点下方的「试试提问」，选中同时提到检验和随访的问题。在句首加上「东院区的」，点右侧箭头。
4. 使用结束后，从「本机工作区」或通知区域退出。单独关闭一个网页标签页可能不会结束本地服务。

如果没有自动弹出页面，可在解压后的 `Nexus` 目录打开 PowerShell，运行 `.\Nexus.cmd open --no-open`，在自己的浏览器打开打印出的本机地址。下文用到的 `nexus-local` 都可以在该目录换成 `.\Nexus.cmd`。

从 [Python 源码包](https://github.com/WUBING2023/VERA-DATA/releases/download/v0.10.0/VERA-DATA-v0.10.0-source.zip)安装时，请用 Python 3.11 以上版本，在新的虚拟环境里打开源码根目录，依次运行以下命令。安装依赖需要访问软件包源，基础试用不需要模型服务。

```bash
python -m pip install .
vera-data demo
nexus-local open
```

## 先验一个能独立核对的问题

> 东院区的门诊登记中，检验记录和随访登记两者都有、两者都没有的各有多少？

从 720 次就诊筛出 282 次。东院区有 258 条检验明细和 176 条随访明细。同一次就诊可以有多条明细，统计时要按就诊号分别归集。

| 东院区 | 有随访 | 无随访 | 合计 |
| --- | ---: | ---: | ---: |
| 有检验 | 91 | 85 | 176 |
| 无检验 | 56 | 50 | 106 |
| 合计 | 147 | 135 | 282 |

在「计算依据与数据版本」里查看四个来源和本次计算方法。「保存候选预览」只保存预览范围内的内容。只有经过独立审批的版本才能走正式交付接口。

如果要让这份示例数据下次还能打开，可在一个全新的目录名下创建工作区。后续直接使用同一份配置。

```bash
nexus-local init visits
nexus-local catalog --config visits/workspace.json
nexus-local ask "按科室统计检验记录条数" --config visits/workspace.json --preview 6
nexus-local open --config visits/workspace.json --preview 6
```

第三条命令统计全部院区。儿科 160 条，内科 169 条，口腔科 115 条，眼科 109 条，耳鼻喉科 55 条，骨科 68 条，合计 **676 条**。

## 换成自己的文件

1. 不带配置启动 `nexus-local open`，点「接入数据」，只选择自己有权处理的 UTF-8 CSV 或 TSV。浏览器会把所选文件内容送到本机进程，确认列范围后只把选中的列放入这个临时工作区。选择前请先排除无权处理的内容。
2. 核对表头和允许使用的字段。一列号码在不同车间能重复时，要带上车间范围。只有在两列确实表示同一类业务编号时，才为它们登记相同的含义。
3. 如果要复用这次选择，请保存登记文件，放在它指向的原始文件旁。重新打开时用 `nexus-local open --review ./workspace.json` 核对权限。请勿打开来源不明的配置。
4. 自有数据默认不显示结果行或原始记录。要允许查看五行结果和两行原始记录，可以显式运行 `nexus-local open --config ./workspace.json --preview 5 --source-preview 2`。预览行数限制不能替代脱敏。

本地浏览器入口最多接入 8 份文件，UTF-8 内容合计 4 MiB，每份最多 96 列和 10,000 条数据，合计 240,000 个单元格。大文件示例见[纽约出租车案例](taxi.md)，它直接使用列式接口。

## 接入数据库和 Agent

- **SQLite**　可以把可信的数据库文件拖到 `Nexus.exe`，或运行 `nexus-local open --database ./orders.sqlite`。先选择允许读取的表和字段。
- **PostgreSQL**　在源码根目录运行 `python -m pip install ".[connectors]"`。管理员用只读账号把连接登记到环境变量 `NEXUS_PG_<别名>`，再用 `nexus-local setup ./workspace.json` 选择可用表。凭据不要写进问题和配置文件。
- **Agent**　点「连接 Agent」生成本机配置。只共享目录时，客户端不能读取结果行。确认客户端及其模型服务获准接收数据后，再允许预览。撤销时需要关掉原有 MCP 进程，删除客户端里的登记并重载。操作示例见 [MCP 接入](agent.md)。

如果系统提示数据版本变化，请重新打开来源，核对字段和口径再重算。遇到无法确定的业务归属，应保留问题并提供事实依据。受阻或待确认都不能当成零条记录。
