# 知识底座 A/B 回归

在仓库根目录运行。依赖 Node 22+ 和支持 `dsh headless --json` 的 DSH CLI，无需 npm install。

1. 从 `evals/cases.example.jsonl` 复制为 `evals/cases.local.jsonl`。示例为虚构题，替换为经复核的脱敏真题。建议先选 15–30 题，业务问答、排查追踪、评审、测试及分支核对分别约占 40%、25%、20%、15%。固定题号，逐条给出可核实要点和禁止错误。文件用仓库相对路径。每周体检的题目草案先人工核对再加入。
2. 在 `KB_EVAL_MODEL_PATCH` 环境变量指定经批准的 **仅模型配置** YAML 文件路径，或用 `--model-patch`。沿用管理员模型的 provider、model 及环境变量凭据，勿复制会话目录或提交密钥。未指定时使用全新 headless 的默认模型与环境变量。执行器绕开线上桥接与并发池，仍会请求所选模型，包括裁判调用。完全离线时请选择本地模型。
3. 使用相同的干净 MASTER 快照，避免在评测中修改代码。工作区和 Skill 根目录须可供模型读取，不要夹带私人配置。每次回答和裁判使用不同临时 DSH_HOME，只读模式下仅开放 read、glob、grep、skill 及本地 Git 查询，不 fetch。裁判在空目录运行，工具集为空。此限制在 DSH 工具层实施，不替代操作系统挂载权限。Windows 可通过 --dsh-bin 指定可执行程序路径，npm 安装的 dsh.cmd 会解析到对应的 Node 入口。

裸仓对比知识底座（推荐 `--runs 3` 同时检验跨轮稳定性与 `Pass^3`）

```bash
node evals/run-eval.mjs --workspace D:/kb-workspaces/MASTER --cases evals/cases.local.jsonl --baseline-skills none --candidate-skills D:/kb-skills/knowledge-base/.agents/skills,D:/kb-skills/system-knowledge --runs 3 --concurrency 1
```

改版前后对比

```bash
node evals/run-eval.mjs --workspace D:/kb-workspaces/MASTER --cases evals/cases.local.jsonl --baseline-skills D:/kb-skills-v1 --candidate-skills D:/kb-skills-v2 --runs 3
node --test evals/tests/*.test.mjs
```

多轮评审默认跑 3 轮，按严格多数统计重复意见。请在任务文件中附上原始 PR 描述、验收条件和可评范围，勿放入后续修复或标准答案。报告将缺少证据或引用未读文件的意见单列。

```bash
node evals/consensus-review.mjs --workspace D:/kb-workspaces/MASTER --skills D:/kb-skills/knowledge-base/.agents/skills,D:/kb-skills/system-knowledge --prompt-file ./review-task.md --runs 3 --title "渠道放款接口预审报告"
```

共识率只衡量通过证据检查的分组中有多少达到重复门槛。单轮或没有可用发现时显示破折号。聚合按位置和类别近似匹配，同一轮在同一方法报告多个问题时再按行拆分。相同误报可能得到全票，同一问题换了分类也可能被拆散。评测时应对照触发条件和实际后果逐条判分，另算同一缺陷连续命中三轮的比例。

每题两组串行，偶数轮交换顺序。每次 headless 默认限时 180 秒，可用 --timeout 修改。裁判输出不符合约定或执行失败即停止，避免把缺失结果当成零分。报告和精简轨迹保存在 evals/results 下，不保存工具原文或模型推理。目录按本地敏感资料管理。

要点覆盖率至少 85% 且无红线才通过。红线包括违反 forbidden_errors 和引用未成功读取的常见文件路径。多轮评测（`--runs >= 2`）会自动计算 **全轮通过率（Pass^N）**、**结论一致率**、**要点稳定率** 并列出 **稳定性波动预警（Flaky 题）**。文件引用按文本规则检查，建议复核同名文件和仅举例的路径。必经文件按相对路径精确匹配，Skill 按成功调用计分。未指定期望、模型未报告用量或分母为零显示破折号。平均耗时包括 CLI 启动，不含裁判。报告先列波动与退化题，再列改善题及步数下降至少 25% 的题。裁判有随机性，先核对题目证据，勿凭一次结果直接删文档。
