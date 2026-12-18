# 知识底座（Business System Knowledge Base · v1）

一套面向**本地单系统多应用**的轻量业务知识底座，让研发团队与现有 Coding Agent（Codex、Claude Code、DeepSeek Harness 等）能低成本沉淀并持续复用**随代码演进**的架构知识、业务规则与历史踩坑经验。

它不建设重型 Web 知识平台或 RAG 向量库，而是通过**「团队共享的 Skill 资产 + 零依赖校验脚本 + 本机私有的环境配置与真代码」**，把“查现状、需求评审、开发、代码评审防坑、测试设计、缺陷复盘”串成低摩擦闭环。

---

## 核心理念

1. **业务知识本身是一个自包含 Skill**：放在 `.agents/skills/<系统>-knowledge/`，与底座方法 Skill 平级存放，复用现有 Agent 的原生触发与加载机制；团队共享、即插即用。
2. **代码永远是唯一事实源**：知识文档只负责“导航、讲清主干、标出常见坑与老文档差异”，不复制粘贴源码全文；Agent 回答业务现状前必须顺着文档中的代码锚点（`` `app/path#symbol` ``）回到本地真代码核验。
3. **工具只做确定性的事**：不造检索/分词/问答包装脚本（搜索和推理直接交给 Agent）；核心脚本 [kb_check.py](kb_check.py) 零第三方依赖、零 Git 依赖，只做两件事——全库断链/坏锚点体检（`check`）和按改动文件反查受影响文档与「常见坑」（`affected`）。
4. **团队共享资产与本机私有环境彻底分离**：所有本机代码路径、日志服务器 IP、只读数据库配置与密钥环境变量名统一收口到本机私有的 `kb-env.json`（`chmod 600`，不入 Git），保证 `.agents/skills/<系统>-knowledge/` 内零个人路径、零凭据。

---

## 整体架构

```mermaid
flowchart TB
    Dev["研发工程师 + 现有 Agent (Codex / Claude Code 等)"]

    subgraph Shared["团队共享层 (可随项目或内网分发，不含个人路径与密码)"]
        direction TB
        subgraph Skills["1. 逻辑层：7 个底座方法 Skill (.agents/skills/)"]
            direction LR
            S1["建库与维护 (knowledge-build)"]
            S2["研测协同 (需求评审 / 开发 / 代码评审 / 测试设计)"]
            S3["排障复盘 (缺陷复盘 / 日志分析)"]
        end

        subgraph Assets["2. 知识资产层：业务知识 Skill (.agents/skills/系统-knowledge/)"]
            direction LR
            A1["SKILL.md (极薄入口：触发词 · 位置指向 · 查证纪律)"]
            A2["architecture.md (架构/横切总入口，超厚按需拆 retrieval/mechanisms 等)"]
            A3["business/*.md (主流程 · 代码锚点 · 常见坑；超20篇按域建子目录)"]
        end

        subgraph Tools["3. 轻工具层"]
            direction LR
            T1["必选核心：kb_check.py (check 锚点体检 / affected 改动反查，零 Git)"]
            T2["可选诊断：内嵌于 knowledge-log-analysis/scripts/diagnostics.py (日志检索 / 只读查库)"]
        end
    end

    subgraph Local["4. 本机私有层 (每人一份，不提交 Git)"]
        direction LR
        Env["kb-env.json (chmod 600，应用路径 + 可选日志/库配置)"]
        Code["本地多应用代码目录 (唯一事实源：app-a / app-b / app-c)"]
        Ops["可选运行态只读源 (Linux 日志机 / Oracle 19c / OceanBase Oracle)"]
    end

    Dev --> Skills
    Dev --> Assets
    Skills --> Assets
    Skills --> Tools
    Assets -. "app/path#symbol 代码锚点" .-> Code
    T1 --> Env
    T1 --> Assets
    T1 --> Code
    T2 --> Env
    T2 --> Ops
```

---

## 单系统核心闭环

知识生成与维护**全程不用 Git**；Git **只在本地代码评审（`knowledge-code-review`）时使用**，用于读取对应应用仓的 `git diff` 并通过管道传给 `kb_check.py affected`，精准带出受影响业务文档与历史「常见坑」。

```mermaid
flowchart LR
    Code["本地多应用代码 (唯一事实源)"]
    OldDoc["遗留老文档 (仅作线索)"]

    Build["1. 冷启动与增量沉淀 (knowledge-build，零 Git)"]
    KB["业务知识 Skill (SKILL.md + architecture.md + business/*.md)"]

    QA["2. 查现状 / 需求评审 / 开发 / 测试设计 (自动命中业务知识 + 回代码实证)"]
    CR["3. 本地 Git 代码评审 (knowledge-code-review)"]
    GitDiff["git diff --name-only 管道输入 kb_check.py affected"]
    Defect["4. 缺陷复盘 (knowledge-defect-analysis)"]
    Check["5. 确定性体检 (kb_check.py check：查断链与坏锚点)"]

    Code --> Build
    OldDoc -. "交叉对账，差异单列" .-> Build
    Build --> KB

    KB --> QA
    Code -. "回答前必核代码" .-> QA

    Code --> GitDiff
    GitDiff --> CR
    KB -. "自动带出受影响文档与常见坑" .-> CR

    Defect -. "把防复发经验回写常见坑" .-> KB
    CR -. "改动触发文档更新" .-> Build
    KB --> Check
    Check -. "拦截坏路径/坏符号" .-> Build
```

---

## 关键设计取舍与 v1 边界（Non-Goals）

本项目在演进中主动砍掉了重型元数据和平台化设计。评审本项目时，以下取舍是**刻意为之**：

| 设计点 | v1 当前做法 | 刻意不做（及原因） |
| --- | --- | --- |
| **文档格式** | 纯自然 Markdown，只要求 3 个必选骨架（核心结论与主流程、代码/数据锚点、常见坑/差异/未核验） | 不使用 YAML Frontmatter、行号锚点、代码片段 SHA-256 哈希或固定 7 节重模板（避免维护成本压垮团队） |
| **问答触发** | 由 `<系统>-knowledge/SKILL.md` 直接承担触发与导航 | 不单独设立 `knowledge-qa` Skill（避免与 `<系统>-knowledge` 产生触发路由竞争） |
| **入口与目录** | `SKILL.md` 只放纯流程与查证纪律（20~30 行极薄入口）；起步一份 `architecture.md` + `business/*.md`，超阈值按需拆横切文档或按业务域建子目录 | 不把全量文档目录或具体细则塞进 `SKILL.md`（防膨胀与多人冲突），不在业务知识 Skill 内堆 `docs/_research/` 副产物 |
| **检索与脚本** | 只有 `kb_check.py`（`check` / `affected`） | 不写分词搜索、`ask` 封装脚本或强制 `testcases.json`（搜索推理是现代 Agent 强项，脚本只保留确定性校验） |
| **Git 角色** | 仅 `knowledge-code-review` 读取本地应用仓 Git | 知识建库、更新与体检零 Git 依赖（兼容本地多应用目录、非 Git 或多仓异构环境） |
| **系统范围** | v1 聚焦**单系统多应用**，跨系统调用只记本侧入参/出参，对端标 `[未核验]` | 不在单系统未跑顺前硬做跨系统统一图谱（二期通过并列挂载多个系统 Skill + 薄交接清单演进） |

---

## 项目结构

### 1. 仓库目录总览

| 路径 | 角色 | 说明 |
| --- | --- | --- |
| [kb_check.py](kb_check.py) | 唯一根目录核心 CLI（必选） | 零依赖、零 Git，被 5 个底座 Skill 共用；提供 `check`（链接与代码锚点体检）与 `affected`（改动文件反查受影响文档及「常见坑」） |
| [kb-env.example.json](kb-env.example.json) | 环境配置模板 | 本机私有 `kb-env.json` 的统一样例：基础必填 `system` / `knowledge_skill` / `apps_root` / `apps`，按需选填 `logs` / `databases` |
| `.agents/skills/` | 底座方法层（7 个 Skill） | 见下表，覆盖建库维护、需求评审、开发、代码评审、测试设计、缺陷复盘与日志/只读查库排查（其中 `knowledge-log-analysis/` 自带内嵌脚本 `scripts/diagnostics.py`、`scripts/runtime/` 与 `references/` 手册） |
| [examples/live-kb-demo/](examples/live-kb-demo/) | 可运行示例 | 单系统多应用（`loan-api` + `loan-batch`）的完整 `kb-env.json` 与业务知识 Skill 示例（[loan-knowledge/SKILL.md](examples/live-kb-demo/.agents/skills/loan-knowledge/SKILL.md)） |
| [docs/LIVE-KNOWLEDGE-BASE.md](docs/LIVE-KNOWLEDGE-BASE.md) | 设计与使用指南 | v1 单系统多应用目录布局、环境配置与维护闭环说明 |
| `tests/` | 单元测试 | 覆盖 [test_kb_check.py](tests/test_kb_check.py)、[test_log_search.py](tests/test_log_search.py)、[test_database_query.py](tests/test_database_query.py)、[test_oracle_query.py](tests/test_oracle_query.py) |

### 2. 7 个底座方法 Skill（`.agents/skills/`）

| Skill | 职责边界 |
| --- | --- |
| [knowledge-build](.agents/skills/knowledge-build/SKILL.md) | 为本地多应用业务系统冷启动或增量维护 `.agents/skills/<系统>-knowledge/`（附结构模板 [SYSTEM-CARD-TEMPLATE.md](.agents/skills/knowledge-build/references/SYSTEM-CARD-TEMPLATE.md)）；零 Git |
| [knowledge-requirement-review](.agents/skills/knowledge-requirement-review/SKILL.md) | 逐句拆需求条款，按[隐性规格清单](.agents/skills/knowledge-requirement-review/references/IMPLICIT-SPEC-CHECKLIST.md)与[深度推演标尺](.agents/skills/knowledge-requirement-review/references/REVIEW-DEPTH-GUIDE.md)追问需求没写的点并做极端样本干跑，对照现行代码与「常见坑」找冲突与遗漏，交付条款覆盖表、待确认问题与任务拆分；不代业务拍板 |
| [knowledge-code-development](.agents/skills/knowledge-code-development/SKILL.md) | 在授权分支按需求改代码并补/跑单测；改前拆条款与任务、定下隐性规格做法并看同类「常见坑」，交付条款实现自查表与受影响的业务文档 |
| [knowledge-code-review](.agents/skills/knowledge-code-review/SKILL.md) | 唯一使用本地应用仓 Git 的流程：先把需求逐条追溯到改后代码找漏实现，再用 `git diff` 管道喂给 `kb_check.py affected` 并按隐性规格核对改动，只读报告有证据的缺陷 |
| [knowledge-test-design](.agents/skills/knowledge-test-design/SKILL.md) | 每个需求条款至少一条用例，结合隐性规格、业务分支与「常见坑」设计边界与回归用例，附条款覆盖表；只设计不运行 |
| [knowledge-defect-analysis](.agents/skills/knowledge-defect-analysis/SKILL.md) | 复盘功能缺陷、测试失败或线上异常的根因与漏检原因，并将防复发核查点回写到对应文档的「常见坑」 |
| [knowledge-log-analysis](.agents/skills/knowledge-log-analysis/SKILL.md) | 自包含的可选运行态排查 Skill：内置 [scripts/diagnostics.py](.agents/skills/knowledge-log-analysis/scripts/diagnostics.py)（`list-log-sources` / `list-log-files` / `search-logs` / `read-log-lines` / `describe-db` / `query-db`）及 [日志查询参考](.agents/skills/knowledge-log-analysis/references/LOG-ANALYSIS.md)、[只读查库参考](.agents/skills/knowledge-log-analysis/references/DATABASE-QUERY.md)，共用 `kb-env.json` |

### 3. 业务知识 Skill 的标准形态（由 `knowledge-build` 产出）

```text
.agents/skills/<系统>-knowledge/
├── SKILL.md           # 极薄检索入口（20~30 行）：触发词、位置指向、检索与查证纪律（不塞全量目录）
├── architecture.md    # 横切总入口：应用分工、体系分流、查码线索、公共机制与共性坑（单板块超 ~150-200 行可按需拆出 retrieval.md / mechanisms.md / 独立子系统文档）
└── business/
    └── <业务主题>.md   # 纯 Markdown（≤20 篇扁平存放，>20 篇按业务域建子目录）：核心结论与主流程 / 代码与数据锚点 / 常见坑、老文档差异与 [未核验]
```

---

## 快速验证（可直接执行）

以下命令在仓库根目录运行，无需外部依赖与网络：

```sh
# 1. 对示例知识库做全库体检（校验 Markdown 相对链接 + 本地代码路径/符号锚点，统计 [未核验]）
python3 -B kb_check.py --env examples/live-kb-demo/kb-env.json check

# 2. 按改动文件反查受影响的架构/业务文档、锚点行号及「常见坑」
python3 -B kb_check.py --env examples/live-kb-demo/kb-env.json affected \
  --file loan-batch/src/jobs/subsidy_sync.py

# 3. 代码评审时的真实管道用法（以本地应用仓 git diff 输出喂给 affected）
# git -C /path/to/loan-batch diff --name-only main...HEAD | \
#   python3 -B kb_check.py --env kb-env.json affected --app loan-batch --stdin

# 4. 运行单元测试套件
# 注：tests/test_log_search.py 中 test_real_loopback_https_and_cert_check 需要本机 loopback HTTPS 绑定权限
python3 -B -m unittest discover -s tests -v
```

---

## 在本地多应用父目录使用

将本仓库的 `.agents/skills/`、[kb_check.py](kb_check.py) 以及一份从 [kb-env.example.json](kb-env.example.json) 复制改写的本机私有 `kb-env.json`（`chmod 600`，不提交 Git）放到你的本地多应用共同父目录，即可在现有 Agent 中直接使用：

| 场景 | 对 Agent 的典型指令 | 触发的 Skill |
| --- | --- | --- |
| 冷启动建库 | 用 `knowledge-build` 为当前目录的 `<系统名>` 初始化 `.agents/skills/<系统>-knowledge/`，先建 `SKILL.md` 和 `architecture.md`。 | `knowledge-build` |
| 增量沉淀 | 把「提款后贴息编号同步」整理到 `<系统>-knowledge/business/提款贴息同步.md`，并跑 `kb_check.py check`。 | `knowledge-build` |
| 业务问答 | 提款成功后贴息编号何时同步？失败如何重试？给出源码出处。 | 自动命中 `<系统>-knowledge` |
| 需求评审 | 对照 `<系统>-knowledge` 里的现行规则和「常见坑」，逐条评审这份需求，列出需求没写清的排序、文件命名格式等隐性规格，并评审任务拆分。 | `knowledge-requirement-review` |
| 开发实现 | 在 `<应用目录>` 实现这条需求并补单测，改前核查同类「常见坑」，交付条款实现自查表和受影响的业务文档。 | `knowledge-code-development` |
| 代码评审 | 对照这份需求审一下 `<应用目录>` 当前改动（或 `main...feature/xxx`），逐条查有没有漏实现，联动 `<系统>-knowledge` 排查业务影响与常见坑。 | `knowledge-code-review` |
| 测试设计 | 结合需求条款、`<系统>-knowledge` 的分支和「常见坑」，为本次改动设计回归测试用例并给出条款覆盖表。 | `knowledge-test-design` |
| 缺陷复盘 | 复盘这次漏推原因，并把防复发核查点回写到 `<系统>-knowledge` 对应文档的「常见坑」。 | `knowledge-defect-analysis` |
| 运行排障（可选） | 按请求号与时间窗查 `kb-env.json` 中登记的日志源或只读库表。 | `knowledge-log-analysis` |

---

## 当前状态与后续演进路线

- **当前状态**：v1 架构、7 个底座 Skill、`kb_check.py`、统一环境配置 `kb-env.json`、可选只读诊断 CLI、示例库与单元测试已完成，并完成基于仿真多应用项目（冷启动建库、跨目录问答、本地 Git 代码评审）的端到端验收；**尚未进入真实生产业务系统试点**。
- **阶段 1（真实单系统试点）**：挑选 1 个真实业务系统（2~5 个应用）冷启动 `SKILL.md`、`architecture.md` 与 3~5 篇高频业务文档，在 1~2 周真实迭代中检验查现状、CR 防坑与文档更新成本。
- **阶段 2（团队共享与防腐化）**：将 `.agents/skills/<系统>-knowledge/` 放入团队共享仓（`kb-env.json` 仍本机私有），在提交/合入环节挂入极简 `kb_check.py check` 体检卡点，按真实多语言代码仓反馈微调锚点识别。
- **阶段 3（多系统联合问答）**：待至少 2~3 个上下游系统各自稳定运行后，同目录并列挂载多个 `<系统>-knowledge/`，仅叠加一层薄「跨系统交接清单」（上游发出锚点 ↔ 接口/MQ/批次 ↔ 下游入口锚点），由 Agent 做双端实证并逐步消除 `[未核验]`。
- **阶段 4（按需可选增强）**：仅在明确痛点出现时，再将 `kb-env.json` 中的运行态日志/只读库接入高频排障系统，或补充多系统 Skill 的轻量拉取分发脚本。

---

## 给审核者的建议关注点

如果你是来审核本项目的 Agent 或研发同事，建议重点从以下 5 个维度找问题、提挑战：

1. **Skill 协作与触发边界**：检查 `.agents/skills/` 下 7 个底座 Skill 与示例 [loan-knowledge/SKILL.md](examples/live-kb-demo/.agents/skills/loan-knowledge/SKILL.md) 之间是否存在职责重叠、触发条件模糊、或互相矛盾的约束。
2. **代码锚点校验的健壮性**：审阅 [kb_check.py](kb_check.py) 及 [tests/test_kb_check.py](tests/test_kb_check.py)，评估其在真实 Java / Spring / MyBatis XML / SQL / YAML / TypeScript / Python 多模块项目中的漏报、误报与路径解析边界。
3. **配置契约一致性**：核对 [kb-env.example.json](kb-env.example.json)、[kb_check.py](kb_check.py)、[diagnostics.py](.agents/skills/knowledge-log-analysis/scripts/diagnostics.py) 及手册文档之间的字段命名、默认值、向后兼容与错误处理是否完全一致。
4. **轻量维护闭环的抗腐化能力**：评估“无 Frontmatter / 无行号哈希 / 仅靠 `check` + `affected` + 研发顺手维护”这套低摩擦设计，在多人协作与高频迭代下可能失效的场景与最小补救措施。
5. **可选诊断工具的只读安全边界**：检查 [knowledge-log-analysis/scripts/](.agents/skills/knowledge-log-analysis/scripts/diagnostics.py)（含 `runtime/log_search.py`、`database_query.py`、`oracle_query.py`）的只读 SQL 拦截、凭据隔离（私有配置或环境变量）、路径越界防护与报错提示。
