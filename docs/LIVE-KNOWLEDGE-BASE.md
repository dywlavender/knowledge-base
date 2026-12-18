# 活知识底座（v1 本地单系统多应用版）

第一版聚焦**本地已有单个业务系统的多个应用仓库**（一个父文件夹下放多个应用子目录，一个应用一个文件夹，暂不做跨系统）。

核心设计极其纯粹：
- **业务知识本身就是一个自包含 Skill**，与其他底座方法 Skill 平级存放在 `.agents/skills/<系统>-knowledge/` 下，严格贯彻**逻辑层与数据层分离 + 起步极简、按需渐进拆分**：
  - `SKILL.md`（极薄逻辑入口，20~30 行）：只写触发词、知识与 `kb-env.json` 位置指向、检索与查证纪律——不写具体架构/业务正文，也不手工维护全量文档目录；
  - `architecture.md`（横切总入口）：起步单文件承载应用分工、体系分流、查码线索、公共机制与共性坑（只写一次，业务文档只链接不复制）；某横切板块超过 ~150–200 行或为独立大型子系统时，按需拆出 `retrieval.md`、`mechanisms.md` 等同级文档并在 `architecture.md` 挂链；
  - `business/<业务主题>.md`（业务知识）：3 块必选 + 按需展开，零 YAML Frontmatter、零行号哈希、零 Git 依赖；≤ 20 篇扁平存放，> 20 篇按业务域建子目录。
- **底座提供 7 个通用方法 Skill + 1 个极简无 Git 校验脚本（`kb_check.py`）**：
  - 搜索与推理完全交给大模型自主完成（不造 `ask`/`search` 脚本，不保留与业务知识 Skill 抢触发的 `knowledge-qa`）；
  - `kb_check.py` 只做两件脚本最擅长的确定性工作：**全库链接与本地代码锚点体检（`check`）**、**按改动文件反查受影响文档与常见坑（`affected`）**；
  - **Git 仅用于代码评审（`knowledge-code-review`）**，从本地应用仓读 `git diff` 后通过管道交给 `kb_check.py affected`。

---

## 目录布局

```text
<本地多应用父目录>/
├── loan-api/                            # 本地已有应用 1（一个应用一个目录）
├── loan-batch/                          # 本地已有应用 2
├── kb-env.json                          # 本机私有环境配置（chmod 600，不提交 Git：代码路径 + 可选日志/数据库）
├── kb_check.py                          # 底座轻校验脚本（纯 Python 标准库，零 Git）
└── .agents/skills/                      # 所有 Skill 平级存放（团队共享，不含本机路径/IP/凭据）
    ├── loan-knowledge/                  # ← 本系统的业务知识 Skill（随代码演进）
    │   ├── SKILL.md                     #   极薄检索入口：触发词 + 位置指向 + 查证纪律（不塞全量目录）
    │   ├── architecture.md              #   横切总入口（应用分工、体系分流、查码线索、公共机制与共性坑；超厚按需拆出独立横切文档）
    │   └── business/                    #   业务知识（≤20 篇扁平存放；>20 篇按业务域建子目录）
    │       └── 提款贴息同步.md
    ├── knowledge-build/                 # ← 底座通用方法 Skill（7 个）
    ├── knowledge-defect-analysis/
    ├── knowledge-requirement-review/
    ├── knowledge-code-development/
    ├── knowledge-code-review/
    ├── knowledge-test-design/
    └── knowledge-log-analysis/
```

---

## 独立环境配置：`kb-env.json`

从 [kb-env.example.json](../kb-env.example.json) 复制为本机私有的 `kb-env.json`（`chmod 600`，不要提交 Git），实现**「团队共享的业务知识 Skill」与「本机私有环境配置」彻底解耦**：
* **基础必填（仅 4 项）**：`system`、`knowledge_skill`、`apps_root`、`apps`（支持一级目录、二级嵌套路径或散落绝对路径）；
* **按需选填（不查日志/不查库可省略）**：`logs`（Linux SSH 节点和只读目录）和 `databases`（Oracle 19c / OceanBase Oracle 只读连接，密码使用私有配置或环境变量）。

---

## 知识文档的组织、生成与更新

1. **纯自然 Markdown（3 块必选 + 按需展开）**：
   * **业务结论与主链路**：有什么写什么（有跑批写跑批、有状态写状态，不硬套空节）；横切公共机制只链接 `../architecture.md`，同族业务共享步骤回链同族文档，不复制。
   * **代码与数据定位**：用自然锚点 `` `应用目录/相对路径#符号名` `` 指向本地代码（支持二级嵌套目录、YAML 点号键与 SQL/配置仓），加注释、加日志、调格式**零误报**。
   * **常见坑 / 口径差异 / 待确认**：踩过的坑直接长在业务现场；历史老文档与现行代码不一致时并列「代码实走 vs 源文档」；未核实或外部系统细节标 `[未核验]`。
2. **生成方式（两步冷启动 + 支持老文档交叉核验，不用 Git）**：
   * 先准备 `kb-env.json` 登记本机应用路径，再用 `knowledge-build` 扫描本地应用，铺出极薄的 `<系统>-knowledge/SKILL.md`（纯流程与查证纪律，不写本机绝对路径与全量目录）和 `architecture.md`（含应用分工、新老多套体系/分流判定、按线索找代码与高频误区、公共机制与共性坑）；
   * 随后按高频问题或需求沉淀 `business/<业务主题>.md`（手头有历史设计/需求文档时可喂给 Agent 与本地真仓交叉核验），再跑一次 `kb_check.py --env kb-env.json check`；后续随文档增多按 `knowledge-build` 阈值渐进拆分横切专题或业务域子目录。
3. **更新方式（事件驱动 + 确定性校验，不用 Git）**：
   * **结构变化（删文件/改路径/重命名类或方法/断链）**：跑 `kb_check.py --env kb-env.json check` 1 秒定位失效锚点与断链，并顺带统计残留的 `[未核验]` 数量提醒；
   * **规则变化（类还在、逻辑改了）**：日常查现状回本地代码核实时发现过期当场提示更新；开发或代码评审改完文件后，用 `kb_check.py --env kb-env.json affected` 列出受影响文档与行号，由 `knowledge-build` 增量修订受影响段落并更新核实日期。

---

## `kb_check.py` 两个命令

```sh
# 1. 全库体检：读 kb-env.json（当前目录存在 kb-env.json 时 --env 也可省略）
python3 -B kb_check.py --env kb-env.json check

# 2. 按改动文件反查受影响的架构/业务文档、行号与「常见坑」
python3 -B kb_check.py --env kb-env.json affected \
  --file loan-batch/src/jobs/subsidy_sync.py

# 代码评审联动本地应用仓 Git diff（唯一使用 Git 的场景）
git -C loan-batch diff --name-only main...feature/retry | \
  python3 -B kb_check.py --env kb-env.json affected --app loan-batch --stdin
```
