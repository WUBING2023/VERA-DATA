<p align="center">
  <a href="README.md">English</a> · <strong>简体中文</strong> &nbsp;|&nbsp; <a href="https://github.com/WUBING2023/VERA-DATA/releases/tag/v0.10.0">下载</a>
</p>

<p align="center">
  <img src="docs/figures/vera-data.png" width="100%" alt="VERA-DATA — Building trusted datasets">
</p>

<p align="center">
  <strong>VERA-DATA v0.10.0</strong> 把分散在不同系统里的记录整理成一份能追溯、能复核的数据集。<br>
  <strong>8 项算法</strong> · 本地工作区 · Python · MCP
</p>

<p align="center">
  <a href="Report/VERA-DATA-Research-20261223-zh.pdf"><strong>技术报告</strong></a> · <a href="#快速使用">快速使用</a> · <a href="src/nexus">源码</a> · <a href="#实测对照">评测</a>
</p>

<h2 align="center">VERA-DATA 如何工作</h2>

系统先确定一行数据代表什么，再检查每个字段来自哪里、关联到了谁，以及哪些记录会在清洗和汇总中消失。

执行引擎 **Nexus** 在获准的数据范围内建立候选计划，比较不同解释对结果的影响。来源证据不足时，业务人员可以补充事实。工作区提供预览，治理服务把交付单独绑定到接收人、用途和数据版本。

<p align="center">
  <a href="docs/figures/engine-en.svg">
    <picture>
      <source media="(max-width: 760px)" srcset="docs/figures/engine-mobile-en.svg">
      <img src="docs/figures/engine-en.svg" width="100%" alt="Nexus 根据需求和已授权的数据范围，在八项操作中选择合适的方法。先核对来源、归属和结果，再交由独立角色审批。来源变化后，重新核验受影响的部分。">
    </picture>
  </a>
</p>

[八项操作与评测映射](docs/engine.md#eight-operations) · [引擎与运行模式](docs/engine.md) · [操作选择](src/nexus/algorithms/routing.py) · [执行与核验](src/nexus/harness/ordinary.py) · [审批接口](src/nexus/api.py)

<h2 align="center">每个编号都能对上，行程方向却可能反了</h2>

纽约出租车用同一张地区表查询上下车地点。在 2024 年 1 月的黄色出租车行程记录中，从皇后区到曼哈顿有 **150,203 次**，反向有 **76,535 次**。如果把上下车字段接反，所有编号仍能匹配，2,964,624 条行程中却会有 2,803,858 条的起终点名称出错。

<p align="center">
  <a href="docs/figures/taxi-en.svg">
    <picture>
      <source media="(max-width: 760px)" srcset="docs/figures/taxi-mobile-en.svg">
      <img src="docs/figures/taxi-en.svg" width="100%" alt="纽约出租车行程。对调上下车字段后，编号匹配率仍为 100%，只有 5.42% 的行程能保持正确的起终点名称。">
    </picture>
  </a>
</p>

本例按官方数据字典预设字段含义，使用四个本地测试身份走审批流程。独立程序重读源文件，逐行核对行号、上车区名和下车区名。**8,893,872 个值全部一致。** 审批前读取、申请人自批、换人读取、改变用途四次尝试均被拒绝。图中的反向结果是对同一批记录做的反例计算，验证范围限于已知字段含义下的执行和权限控制。

[复跑本例](docs/taxi.md) · [示例代码](examples/nyc_taxi.py) · [汇总结果](docs/taxi-result.json)

## 快速使用

**Windows 64 位电脑**　[下载免安装包](https://github.com/WUBING2023/VERA-DATA/releases/download/v0.10.0/VERA-DATA-0.10.0-windows-x64.zip)，[核对校验值](docs/reproduction.md#check-a-download) 后完整解压。进入 `Nexus` 文件夹，双击 `Nexus.exe` 打开中文工作区。首次启动使用合成示例，无需登录、安装 Python 或填写模型密钥。也可以在这个文件夹中打开 PowerShell，运行 `.\VERA-DATA.cmd demo`。

**Python 3.11 及以上版本**　解压[源码包](https://github.com/WUBING2023/VERA-DATA/releases/download/v0.10.0/VERA-DATA-v0.10.0-source.zip)或克隆主仓库，在源码根目录打开终端。建议使用新的虚拟环境。

```bash
python -m vera_data scores
python -m pip install .
python -m vera_data demo
```

第一条命令只用 Python 标准库就能复算成绩。最后一条会在临时目录生成 SQLite 数据库、CSV 文件和随访记录，不调用模型。你会看到，**东院区 282 次就诊中，91 次既有检验也有随访，50 次两者都没有。**

<p align="center">
  <a href="docs/figures/architecture-en.svg">
    <picture>
      <source media="(max-width: 760px)" srcset="docs/figures/architecture-mobile-en.svg">
      <img src="docs/figures/architecture-en.svg" width="100%" alt="合成示例。就诊 V000016 有两条检验和两条随访，仍只计一次。东院区 91 次两类记录都有，85 次只有检验，56 次只有随访，50 次两者都没有。">
    </picture>
  </a>
</p>

一次就诊可能有多次检验和随访。系统先按就诊号分别归集，再逐次判断有没有记录，避免重复计数。示例还会独立复核七个统计值，并检查源文件是否保持不变。

```bash
nexus-local open
```

[接入自己的数据](docs/quickstart.zh-CN.md) · [连接本地 Agent](docs/agent.md) · [试用八项操作](examples/operations.py) · [Python 接口](docs/engine.md#interfaces)

## 实测对照

[技术报告](Report/VERA-DATA-Research-20261223-zh.pdf) · [医疗案例](docs/icu-stays.md) · [报告主表 CSV](docs/report-results.csv) · [两项公开参照与计分方法](docs/standings.md) · [旧版预算对照 CSV](docs/benchmark-results.csv)

2026 年 12 月 23 日核对的两张官方榜单均未收录本地版本。**下列位置是将本地结果按显示分数插入指定范围后的数值位置。**

- **DataAgentBench** 的 54 题各运行五次，267/270 次正确，按 12 个数据集等权得到 **98.33%**。在包含调优配置的 75 条公开记录中，只有 DataGallery + 语义层（Qwen3.8-Max，99.17%）更高。按分数插入为 2/76。这一版本用过官方提示和公开题反馈，不具备当前通用组的提交资格。
- **BIRD-SQL** 的冻结候选选优在 Dev 20251106 上通过 1,054/1,534 题，**68.71%**。11 条明确标为同版的记录中有 5 条更高，最高为 RS 的 72.69%。按分数插入为 6/12。若计入版本混杂的全部 134 条 Dev 数值，有 61 条更高。没有隐藏 Test 分数。

<p align="center">
  <a href="docs/figures/benchmarks-en.svg">
    <picture>
      <source media="(max-width: 760px)" srcset="docs/figures/benchmarks-mobile-en.svg">
      <img src="docs/figures/benchmarks-en.svg" width="100%" alt="八项研究的独立对照。DAB 为 98.33%，最高公开记录为 99.17%。BIRD 为 68.71%，同版标记的最高公开分为 72.69%。">
    </picture>
  </a>
</p>

- **找表与融合。** LakeBench 的前十个推荐位置合计多命中 711 次。MaDI 比作者 P4 公开表复评分数高 5.23 个百分点。给作者分组也用上同一种取值算法后，差距缩到 0.15 个百分点。
- **清洗与图谱更新。** 限定清洗范围后，答案 F1 相同，其他位置却净多保留了 7,693 个正确值。KGI 的 93.92% 对应纯 RDF 输入，另一组纯文本实验只有 16.12%。
- **受控对照。** 单请求 DAB 实验为 84.16% 对 65.99%，后者只迁移了 Phoenix 的查询工具。冻结评分库上，原始双候选 BIRD 为 61.99%，AskData 迁移版 65.65%，CHESS 双模板 65.38%。
- **制表与选材。** ELT 多做对 11 张表，但双方都只做完了 100 条管道中的 22 条。DataPrep 展示九个相关系数的均值，对照使用本地特征。

在本报告源码根目录运行以下命令。前两项使用 Python 标准库复算公开参照与历史证据。最后一项需安装当前源码，可改用自己的授权 CSV。旧版 v0.10.0 下载包仅保留早期试用入口和原始对照。

```bash
python -m vera_data standings
python Report/paper/recalculate.py
python -m vera_data roles examples/tlc-borough-pairs.csv --left pickup --right dropoff --count trips
```

**另一种数据也有同样的风险。** 交换主客队编号之后，25,979 场比赛仍全部匹配，总数仍为 40,127 球。按球队、赛季和联赛统计，1,481 个主场进球合计中却有 1,425 个改变。[用 `--by` 保留比赛轮次，查看计算与对照](docs/role-context.md)。

[全部十二项研究范围与对照](docs/evaluation.md) · [复算代码](vera_data/scores.py) · [专项评测适配器](src/nexus/bench) · [DAB 和 BIRD 的提交限制](docs/evaluation.md#before-using-a-historical-result) · [中文方法与局限](Report/VERA-DATA-Research-20261223-zh.pdf)

## 复现与验证

- [安装与测试](docs/reproduction.md)。源码包含运行引擎、测试、独立核验程序、合成示例、技术图生成程序和报告源文件。外部数据集、私有轨迹和模型凭据不随包发布。
- [中文报告](Report/VERA-DATA-Research-20261223-zh.pdf) · [英文报告](Report/VERA-DATA-Research-20261223.pdf) · [用 XeLaTeX 编译](Report/README.md)
- [版本说明](CHANGELOG.md) · [SHA-256 校验清单](https://github.com/WUBING2023/VERA-DATA/releases/download/v0.10.0/SHA256SUMS) · [安全说明](SECURITY.md)
- [参与贡献](CONTRIBUTING.md) · [反馈问题](https://github.com/WUBING2023/VERA-DATA/issues)

## 许可与引用

版权所有 © 2026 Bin Wu · VERA AI

[MIT + NO CLAUDE 1.0](LICENSE) 是附有限制条款的源码可用许可。第 2 条列明 Anthropic 及相关方的排除范围。第三方组件保留各自许可，详见[署名与材料范围](NOTICE.md)。引用方式见 [CITATION.cff](CITATION.cff)，请同时记录所用版本和提交号。
