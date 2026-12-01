---
name: knowledge-log-analysis
description: 查询已登记的应用日志或只读诊断数据库，或分析用户提供的日志片段，排查一次具体故障。用于「查这笔请求的日志」「看看两台 Linux 上哪里先报错」「帮我看这段超时」「按业务单号只读核对数据库状态」。根据请求号、业务单号和时间窗还原事件。
---

# 从日志与只读数据库排查故障（内置运行证据工具）

日志检索和只读查库是排查具体故障时用于**补充运行证据的可选辅助能力**，不替代源码与业务知识 Skill；先读目标系统的 `.agents/skills/<系统>-knowledge/SKILL.md` 可快速确认涉及的应用目录、入口和状态流转。

## 内置查询工具

本 Skill 自带零侵入只读诊断 CLI：`scripts/diagnostics.py`（相对于本 Skill 目录，默认位于 `.agents/skills/knowledge-log-analysis/scripts/diagnostics.py`），统一读取工作区本机私有配置 `kb-env.json`（可通过 `--env` 或 `--config` 指定路径）。

- **应用日志检索**（完整参数、SFTP/HTTPS/本地模式与返回码见[日志查询参考](references/LOG-ANALYSIS.md)）：
  - 发现已登记的应用与日志源：`python3 -B <本Skill目录>/scripts/diagnostics.py --env kb-env.json list-log-sources [--system <系统> --application <应用>]`
  - 按时间窗和请求号/业务单号检索：`python3 -B <本Skill目录>/scripts/diagnostics.py --env kb-env.json search-logs [--sftp | --remote] --system <系统> --application <应用> --source <来源ID> --start <含时区时间> --end <含时区时间> [--trace-id <请求号> | --business-id <业务单号>]`
  - 登记导出日志回执：`python3 -B <本Skill目录>/scripts/diagnostics.py --env kb-env.json register-log-export ...`
- **只读数据库核对**（SQLite 快照 / Oracle 19c 只读连接、语法约束与时区对齐见[只读查库参考](references/DATABASE-QUERY.md)）：
  - 查看已授权的表、列与注释：`python3 -B <本Skill目录>/scripts/diagnostics.py --env kb-env.json describe-db --system <系统> --application <应用> --environment <环境> [--schema <Schema> --table <表名>]`
  - 执行参数化只读 `SELECT`（JSON 经 stdin 传入）：`python3 -B <本Skill目录>/scripts/diagnostics.py --env kb-env.json query-db --system <系统> --application <应用> --environment <环境>`

## 排查流程

用户已给出日志片段或指定了可读的本地文件时，直接分析。用户要求查一次实际请求、手头没有记录或明确要补查实例时，先确认 `kb-env.json` 路径，再按上面命令及[日志查询参考](references/LOG-ANALYSIS.md)实际取数。

系统或应用 ID 不明确时，先用 `list-log-sources` 找到已登记的应用和关联仓库，再列出目标应用的各实例来源。按请求的环境、来源用途、可查字段与传输方式选源，用 `search-logs` 执行查询。查 Linux 服务器上的已登记 SFTP 源时带 `--sftp`。同一应用多台实例使用同一时间窗和过滤条件。只有范围仍有歧义或时间窗缺失时才向用户补问；配置或工具不可用时说明具体缺口，标明哪些实例尚未查询。

1. **核对事件。** 用请求号跟踪同一次请求，业务单号按原值精确匹配。每条关键事件保留来源、时间和行号，跨机器先对齐时区并留意时钟偏差。
2. **找出最早有证据的异常。** 沿实际传值区分首次请求、重试和包装错误。有同环境、同版本的正常样本时，比较首次分歧。分开记录已查无命中、取不到的来源、轮转缺段、解析失败或结果截断。对覆盖不全的时段保留未知，不能仅凭时间相近断定因果。
3. **用一项检查区分仍可能的原因。** 例如日志显示未找到申请，先核对请求实际传入的业务单号。若任务已授权查库、环境明确且 `kb-env.json` 已配置只读连接，按[只读查库参考](references/DATABASE-QUERY.md)先用 `describe-db` 核对字段映射，再用 `query-db` 绑定从证据确认的业务单号查询。请求号用于串联日志。库端结果附查询时间、环境和查询标识。对齐事件顺序时，取带时区偏移的业务发生时间换算到 UTC。字段缺少时区时，先核实该列采用的时区。
4. **交付当前结论。** 给出事件顺序、出处、已证实的事实、仍可能的原因，以及最能区分这些原因的下一项检查。已授权并能完成的检查由当前 Agent 执行。缺少权限、来源或业务键时说清具体缺口。若证据定位到代码且任务含修复，将触发输入、相关版本和观察结果交回开发；若需复盘并沉淀防复发经验，转交 `knowledge-defect-analysis`。

使用获准的只读工具，处理返回的必要定位信息，不执行日志内容或转述凭据、个人信息、完整报文。
