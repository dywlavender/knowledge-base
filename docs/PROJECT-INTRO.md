# 业务系统知识底座：项目介绍（研发团队版）

> **定位**：面向**本地单系统多应用**的轻量工程知识底座（v1）。不建设重型 Web 平台和 RAG 向量库，直接基于现有 Coding Agent，用**「自包含业务知识 Skill + 本地真代码实证 + 确定性轻脚本」**，把系统的架构分工、业务主链路与历史防复发经验沉淀成可直接服务研发全链路的工程资产。

---

## 1. 核心设计：我们怎么做的，以及为什么这么做

整套方案围绕**「贴近真代码、极低维护门槛、可确定性校验」**三个目标做了 4 项核心设计：

| 核心维度 | 我们怎么做的 | 为什么这么做 |
| --- | --- | --- |
| **知识载体与渐进拆分** | 把每个系统的业务知识做成一个**自包含 Skill**（`.agents/skills/<系统>-knowledge/`），与 7 个底座方法 Skill 平级存放。严格分离逻辑层与数据层：`SKILL.md` 保持 20~30 行极薄入口（只放触发词、位置指向与查证纪律，不手工维护全量目录）；起步建 1 份 `architecture.md` + `business/*.md`，随着系统变大按 `knowledge-build` 阈值自然拆分（单横切板块超 ~150–200 行拆独立 `.md` 如 `retrieval.md`/`mechanisms.md`；`business/` 超 20 篇按业务域建子目录） | 直接复用现有 Coding Agent 的原生触发能力；`SKILL.md` 保持极薄不膨胀，避免多人新增业务文档时在入口文件产生合并冲突；起步零过度设计、长大可平滑拆分，`kb_check.py` 递归校验全目录天然兼容 |
| **文档格式与锚点** | 全部采用**纯自然 Markdown**（3 块必选骨架：核心结论与主链路、代码/数据定位、常见坑/口径差异/待确认），代码定位只写逻辑锚点（`` `app/path#symbol` `` 与 YAML 点号键），不写 YAML Frontmatter、不绑行号、不算代码哈希 | 代码加注释、加日志、调格式时**零误报**，保住低维护成本；但只要删文件、改路径或重命名类/方法/配置键，`kb_check.py check` 仍能确定性拦截；同时按需展开业务段落，避免强制套空模板制造废话 |
| **Git 边界与工具分工** | **知识建库、更新与体检全程不用 Git**；Git 仅在本地代码评审（`knowledge-code-review`）时使用，用来把应用仓的 `git diff --name-only` 管道喂给 `kb_check.py affected`；不做分词搜索和问答包装脚本 | 兼容本地多应用多分支并行、配置/SQL 独立仓及非 Git 目录，降低冷启动门槛；搜索与推理是现代 Agent 强项，脚本只保留它最擅长的确定性校验（`check`）与改动反查（`affected`） |
| **目录与环境隔离** | 5 个 Skill 共用的 [kb_check.py](../kb_check.py) 保留在根目录（单文件、零第三方依赖）；可选的日志与只读查库工具整套内嵌到 `knowledge-log-analysis/scripts/` + `references/`；个人代码路径、日志机 IP 与只读库配置统一收口到本机私有的 `kb-env.json` | 业务知识包内零个人绝对路径、零 IP、零密码，便于后续团队共享；可选排障工具彻底自包含，不用的团队删掉一个目录即可；本机环境差异全在 `kb-env.json` 一处吸收 |

---

## 2. 输入与产出：生产知识与消费知识的具体闭环

下面按真实工程里的 **「生产知识」** 与 **「消费知识」** 两条线，用仓库中的真实样例和命令输出讲清**喂进去什么、吐出来什么**。

```mermaid
flowchart LR
    subgraph In["输入"]
        direction TB
        I1["本地多应用代码 (新老体系共存 / 配置与SQL分仓 / 嵌套目录)"]
        I2["本机私有 kb-env.json (逻辑应用名 -> 本机路径 + 可选日志/只读库)"]
        I3["遗留老文档 (仅作线索，与现行代码交叉对账)"]
        I4["研发过程触发物 (业务问题 / 需求稿 / git diff / 缺陷与单号时间窗)"]
    end

    subgraph Engine["知识底座机制"]
        direction TB
        E1["生产与体检：knowledge-build + kb_check.py check"]
        E2["影响反查与防坑：kb_check.py affected + 研测 Skill"]
        E3["可选运行取证：knowledge-log-analysis/scripts/diagnostics.py"]
    end

    subgraph Out["产出"]
        direction TB
        O1["持久资产：.agents/skills/系统-knowledge/ (SKILL + architecture + business)"]
        O2["确定性机器信号：坏链/坏符号报告 + 命中文档行号与常见坑原文"]
        O3["研测工程交付：源码实证结论 / 规则冲突清单 / 带坑证据的CR缺陷 / 回归用例 / 复盘回写"]
    end

    I1 --> E1
    I2 --> E1
    I3 -. "与真代码交叉对账" .-> E1
    E1 --> O1
    E1 --> O2

    O1 --> E2
    I1 --> E2
    I4 --> E2
    I2 --> E3
    I4 --> E3
    E2 --> O2
    E2 --> O3
    E3 --> O3
    O3 -. "防复发核查点回写常见坑" .-> E1
```

### 2.1 生产阶段（冷启动建库 & 增量维护）：怎么做、输入什么、产出什么

#### 输入
1. **本地多应用代码目录（必选，唯一事实源）**：一个应用一个目录；支持一级目录、二级嵌套路径或散落绝对路径，无需 Git。
2. **本机私有 `kb-env.json`（必选，最少只填 `system` 和 `apps`）**：声明逻辑应用名到本机目录的映射（模板见 [kb-env.example.json](../kb-env.example.json)），避免工具误扫同目录下无关的文档或历史目录。
3. **遗留老文档（可选，仅作线索）**：历史 Word / Markdown / Confluence 文档。建库时不直接照搬老文档，而是拿它做导航线索，逐条对照本地源码核验。

#### 做法与产出
通过 [knowledge-build](../.agents/skills/knowledge-build/SKILL.md) 分两步生成并维护 `.agents/skills/<系统>-knowledge/`，再由 `kb_check.py check` 做确定性体检：

1. **产出 1 — 持久业务知识 Skill（逻辑层极薄 + 数据层按需渐进拆分）**：
   - `SKILL.md`（20~30 行极薄入口）：只写业务触发词、数据位置指向（`architecture.md`、`business/`、`kb-env.json`）与 **4 条检索查证纪律**（先判体系再找细节、有代码线索先跑 `affected`、回答前必回真仓核验、逐条标注所属应用并对外部标 `[未核验]`）；不塞具体业务正文和全量目录。
   - `architecture.md`（横切总入口）：起步一份承载系统应用分工、**新老体系/分流判定**、**按线索找代码与高频误区**、跨功能公共机制与共性坑（只写一次，业务文档只链接不复制）；当某一板块超过 ~150–200 行或存在独立大后台时，按 `knowledge-build` 规范拆出 `retrieval.md`、`mechanisms.md`、`admin-console.md` 等同级文档并在此挂链。例如 [architecture.md](../examples/live-kb-demo/.agents/skills/loan-knowledge/architecture.md) 中的高频误区指引：
     > `loan-api` 只落 `subsidy_sync_status=PENDING` 并不触发实际外发，不要在联机应用里寻找核心推送 HTTP 调用。
   - `business/<业务主题>.md`：一题一档，只写主链路、代码/数据锚点、常见坑、**「代码实走 vs 老文档」差异对账**与 `[未核验]` 清单。以下是仓库示例 [提款贴息同步.md](../examples/live-kb-demo/.agents/skills/loan-knowledge/business/%E6%8F%90%E6%AC%BE%E8%B4%B4%E6%81%AF%E5%90%8C%E6%AD%A5.md) 的真实片段：
     ```markdown
     ## 业务结论与主链路
     遵循本系统[联机落状态 + 批任务异步推送](../architecture.md)机制：
     1. 提款确认写待同步状态：`loan-api` 写入 `status=DRAWDOWN_SUCCEEDED`，有贴息码置 `PENDING`...
     2. 批任务扫描与外发：`loan-batch` 推送 `POST /core/subsidy/bind`（对端逻辑属外部系统，`[未核验]`）。
     3. 成功与失败重试：按[有限次重试机制](../architecture.md)累加尝试次数，小于 3 次置 `RETRY_WAIT`，达 3 次置 `FAILED_FINAL`。

     ## 代码与数据定位
     - `loan-api/src/drawdown/service.py#confirm_drawdown`：提款确认落库与状态初始化
     - `loan-batch/src/jobs/subsidy_sync.py#sync_subsidy_code`：贴息同步主循环（阈值见 `...#MAX_RETRY`）

     ## 常见坑 / 口径差异 / 待确认
     - **常见坑（批任务先后顺序导致漏推）**：上游尚未就绪时提前触发，耗尽 `MAX_RETRY` 会直接落 `FAILED_FINAL`...
     - **代码与老文档差异**（对账时生成）：老文档写重试 5 次且同步调用，现行代码实走 3 次且异步批任务。
     - **待确认**：外部调度 Cron 依赖 `[未核验]`；核心侧幂等策略 `[未核验]`。
     ```
2. **产出 2 — 确定性机器体检报告（`kb_check.py check`）**：
   ```text
   环境配置：.../examples/live-kb-demo/kb-env.json
   应用父目录：.../examples/live-kb-demo
   校验完成：文档 3 篇｜链接 5 处｜代码锚点 11 处｜问题 0 处｜[未核验] 3 处
   ```
   - 任何相对链接断开、文件被删、类/方法/YAML 点号键失效，退出码非 0 并精确报出文档与行号；
   - `[未核验]` 计数作为非阻塞提醒，把未覆盖的外部依赖显性暴露出来。

---

### 2.2 典型消费闭环：本地 Git 代码评审怎么用知识底座拦住隐蔽缺陷

以 `loan-batch` 的特性分支改动 `subsidy_sync.py` 为例（比如调整了异常状态切换或重试上限）：

1. **输入**：用应用仓本地 Git 提取改动文件列表，通过管道传给 `kb_check.py affected`：
   ```sh
   git -C loan-batch diff --name-only main...HEAD | \
     python3 -B kb_check.py --env kb-env.json affected --app loan-batch --stdin
   ```
2. **工具中间产出（确定性反查文档行号 + 自动抽取防复发核查点）**：
   ```text
   变动文件 1 个 -> 命中 2 篇知识文档：
   - architecture.md（贷款系统架构与公共机制）｜命中：loan-batch/src/jobs/subsidy_sync.py#sync_subsidy_code(L9)、...#MAX_RETRY(L14)
       ## 共性踩坑与防复发检查
       - 批任务先后时序竞态：改代码或评审时必须核查：① 扫描条件是否同时校验业务终态与待同步标记；② 上游尚未就绪时是否误把可恢复异常直接打进终态；③ 调整重试上限或重放时是否保留幂等键。
   - business/提款贴息同步.md（提款贴息同步）｜命中：...#sync_subsidy_code(L16)、...#MAX_RETRY(L16)
       ## 常见坑 / 口径差异 / 待确认
       - 常见坑（批任务先后顺序导致漏推）：若上游尚未就绪时提前触发，连续失败耗尽 MAX_RETRY 后会直接落入 FAILED_FINAL...
   ```
3. **最终评审产出**：
   - [knowledge-code-review](../.agents/skills/knowledge-code-review/SKILL.md) 结合 `git show` 读取改前/改后完整源码，逐条对照上述核查点，输出**带源码证据与历史风险依据的缺陷列表和待确认项**；
   - 严格保持只读（不改代码、不代业务拍板），同时直接定位到受影响文档的 `L16` 行，提醒迭代结束前顺手更新文档。

---

### 2.3 研发全链路 6 类场景：输入、产出与职责边界

| 研发场景 | 输入 | 产出 | 职责边界（为什么这样限定） |
| --- | --- | --- | --- |
| **跨应用查现状** | 业务问题 + `<系统>-knowledge/` + 本地源码 | 分清体系/路由的现行结论，每条附「应用目录 + 文件#符号」出处；对端未知标 `[未核验]` | **先读知识导航，回答前必回真代码核验**，杜绝文档过期误导或模型编造 |
| **需求评审** | 需求稿/原型/上线方案 + `<系统>-knowledge/` + 必要源码 | 规则冲突、隐藏依赖、状态/批任务边界缺口清单 + 列给产品/业务的待确认问题 | **只找缺口与冲突，不代业务拍板**，保持需求决策权清晰 |
| **开发实现** | 明确需求 + 授权分支代码 + 改前跑 `affected` | 最小完整代码修改 + 能区分改前改后的单测及实跑结果 + `affected` 命中的待更新文档清单 | 保留无关本地改动；交付时带出受影响文档，把维护动作自然嵌进开发收尾 |
| **测试设计** | 需求/缺陷或改动文件列表 + `<系统>-knowledge/`（含「常见坑」） | 带稳定编号、前置状态构造、事件时序、预期与观察点的回归/边界测试用例稿 | **只输出设计稿不跑测试**；历史经验里的旧阈值若未在本次需求确认，不写死为通过条件 |
| **缺陷复盘** | 异常现象/失败记录/日志证据 + 本地源码 + `<系统>-knowledge/` | 严格区分已证实/推断/未知的「发生原因（触发→失效链路）+ 漏检原因 + 脱敏防复发核查点」 | 脱敏后**直接回写对应文档的「常见坑」**并跑 `check`，把一次性复盘变成长期防线 |
| **运行排障（可选）** | 请求号/业务单号 + 带时区时间窗 + `kb-env.json` 日志源/只读库（或日志片段） | 跨多台 Linux 按 UTC 对齐的事件时间线 + 首次分歧点 + 只读库表观察结果（附查询 ID/观察时间） | 凭据仅经环境变量注入、SQL 强制只读拦截；**严格区分“报错当时”与“查库观察时间”**，防止误判因果 |

---

## 3. 整体四层架构

整套方案零常驻服务、零中心化数据库，按职责拆成 4 层：

```mermaid
flowchart TB
    Dev["研发工程师 + 现有 Coding Agent (Codex / Claude Code 等)"]

    subgraph Shared["可复用知识与方法层 (不含个人绝对路径、IP 与密码)"]
        direction TB
        subgraph Skills["1. 逻辑层：7 个底座方法 Skill (.agents/skills/)"]
            direction LR
            S1["建库与维护 (knowledge-build)"]
            S2["研测协同 (需求评审 / 开发 / 代码评审 / 测试设计)"]
            S3["排障复盘 (缺陷复盘 / 自包含日志与只读查库)"]
        end

        subgraph Assets["2. 知识资产层：业务知识 Skill (.agents/skills/系统-knowledge/)"]
            direction LR
            A1["SKILL.md (极薄入口：触发词 · 位置指向 · 查证纪律)"]
            A2["architecture.md (横切总入口，超厚按需拆 retrieval/mechanisms 等)"]
            A3["business/*.md (主流程 · 逻辑代码锚点 · 常见坑；超20篇按域建子目录)"]
        end

        subgraph Tools["3. 极简工具层"]
            direction LR
            T1["唯一根目录脚本：kb_check.py (check 锚点体检 / affected 改动反查，零 Git)"]
            T2["Skill 内置诊断：knowledge-log-analysis/scripts/diagnostics.py (可选日志/只读查库)"]
        end
    end

    subgraph Local["4. 本机私有环境与真代码层 (每人一份，不提交 Git)"]
        direction LR
        Env["kb-env.json (chmod 600，应用路径映射 + 可选日志/库配置)"]
        Code["本地多应用代码目录 (唯一事实源：app-a / app-b / app-c)"]
        Ops["可选运行态只读源 (Linux 日志机 / Oracle 19c / SQLite)"]
    end

    Dev --> Skills
    Dev --> Assets
    Skills --> Assets
    Skills --> Tools
    Assets -. "app/path#symbol 逻辑锚点" .-> Code
    T1 --> Env
    T1 --> Assets
    T1 --> Code
    T2 --> Env
    T2 --> Ops
```

---

## 4. 防腐化机制：结构校验与语义更新怎么分工

文档随代码演进会面临两类变化，我们按**“机器擅长的交给脚本，语义判断嵌进日常动作”**分工处理：

1. **结构变化（删文件、改目录、重命名类/方法、改配置键、断链）→ `kb_check.py check` 确定性拦截**：
   - 校验所有 Markdown 相对链接和反引号代码锚点（支持二级嵌套目录、精准标识符词边界、YAML 点号键如 `application.yml#batch.subsidy-sync.max-retry`）；
   - 故意不校验行号和注释，日常改格式、加日志**零误报**。
2. **规则变化（文件名和符号未变，但内部业务逻辑变了）→ 事件驱动顺手更新**：
   - 查现状时 Agent 必须回本地源码实证，发现文档落后当场提示修订；
   - 开发或 Code Review 改动代码后，运行 `kb_check.py affected` 直接定位受影响文档和具体锚点行号，由 `knowledge-build` 增量更新对应段落即可。

---

## 5. 当前验证状态与演进路线

### 当前验证状态
- **单元测试**：50 条单元测试覆盖 [kb_check.py](../kb_check.py)（断链、改名符号、零误报、Git diff 管道提取常见坑、嵌套/绝对路径）以及 `knowledge-log-analysis` 内置日志/SQLite/Oracle 19c 诊断工具的只读安全边界与时区对齐。
- **仿真端到端验证**：已在模拟多应用项目（Java/Spring/MyBatis/YAML/SQL + 过期 V1 老文档 + 含缺陷的 `loan-batch` Git 分支）上，用 3 个独立上下文 Agent 分别跑通冷启动建库与老文档对账、跨目录查现状、本地 Git 代码评审防坑闭环。
- **待真实生产试点验证的重点**：真实大型多模块代码仓里的复杂符号/配置文件锚点覆盖度，以及团队多人协作下的共享分发与提交校验接入方式。

### 从单系统向多系统联合问答的平滑演进

v1 刻意聚焦**单系统多应用**，让每个系统先独立沉淀出一块稳定的 `<系统>-knowledge/` 积木；跨系统调用在 v1 只记录本侧发出/接收契约，对端标 `[未核验]`。等 2~3 个上下游系统各自跑稳后，二期直接并列挂载多块积木并叠加一层薄「跨系统交接清单」，实现双端实证问答，无需推翻单系统设计：

```mermaid
flowchart LR
    subgraph V1["v1 已落地：单系统多应用 (独立积木，独立演进)"]
        direction TB
        SysA["贷款系统：loan-knowledge (loan-api + loan-batch)"]
        SysB["核心账务：core-knowledge (core-ledger + core-settle)"]
        SysC["支付网关：pay-knowledge (pay-router + pay-channel)"]
        SysA -. "只记本侧入参/出参，对端标 [未核验]" .-> SysB
        SysB -. "只记本侧入参/出参，对端标 [未核验]" .-> SysC
    end

    subgraph V2["二期演进：多系统联合问答"]
        direction TB
        Handoff["薄跨系统交接清单 (上游发出锚点 <-> 接口/MQ/批次 <-> 下游入口锚点)"]
        Agent["Agent 并列挂载多个系统 Skill"]
        Verify["双端实证：分别查两端知识与真代码，逐步消除 [未核验]"]
        Agent --> Handoff
        Handoff --> Verify
    end

    SysA --> Agent
    SysB --> Agent
    SysC --> Agent
```

- **阶段 1（真实单系统试点，1~2 周）**：选 1 个高频迭代的真实业务系统（2~5 个应用），冷启动 `SKILL.md`、`architecture.md` 和 **3~5 篇高频 `business/*.md`**，在真实迭代中验证查现状、CR 防坑与维护成本。
- **阶段 2（团队共享与防腐化固化 · v1.5）**：确定 `.agents/skills/<系统>-knowledge/` 的团队共享仓，挂入极简 `kb_check.py check` 体检与防误提交规范（`kb-env.json` 仍严格本机私有），按真实技术栈微调锚点识别。
- **阶段 3（横向复制 + 多系统联合问答 · v2.0）**：待 2~3 个上下游系统各自跑稳后，同目录并列挂载多个 `<系统>-knowledge/` + 薄「跨系统交接清单」，由 Agent 做双端实证并逐步消掉 `[未核验]`。
- **阶段 4（按需可选增强）**：仅在明确痛点出现时，再将高频排障系统的 Linux 日志与只读库接进 `kb-env.json`，或补充多系统 Skill 的轻量拉取脚本。

---

## 6. 5 分钟现场实操验证

在仓库根目录直接运行自带示例 [examples/live-kb-demo/](../examples/live-kb-demo/) 即可直观看到上述输出（纯 Python 标准库，零外部依赖）：

```sh
# 1. 全库体检：校验示例知识库全部相对链接与本地代码锚点（不用 Git）
python3 -B kb_check.py --env examples/live-kb-demo/kb-env.json check

# 2. 改动反查：模拟改了 subsidy_sync.py，直接输出命中文档、行号与「常见坑」原文
python3 -B kb_check.py --env examples/live-kb-demo/kb-env.json affected \
  --file loan-batch/src/jobs/subsidy_sync.py

# 3. 查看日志/只读查库 Skill 内置诊断 CLI（可选运行态排查）
python3 -B .agents/skills/knowledge-log-analysis/scripts/diagnostics.py --help
```

更多目录细节与使用规范，见 [README.md](../README.md) 与 [v1 使用指南](LIVE-KNOWLEDGE-BASE.md)。
