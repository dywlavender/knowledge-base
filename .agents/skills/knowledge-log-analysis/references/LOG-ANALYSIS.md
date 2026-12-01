# 日志检索与异常排查

已有日志片段或指定文件时，直接用[日志排查 Skill](../SKILL.md)分析。需要检索应用日志时，由 Agent 执行本 Skill 内置的 `scripts/diagnostics.py`。日志源登记一次，之后可以直接用请求号和时间窗提问。

## 1. 查一次实际请求

默认以工作区根目录（含 `kb-env.json` 的目录）为命令工作目录，工具位于 `.agents/skills/knowledge-log-analysis/scripts/diagnostics.py`。实际配置统一使用本机私有 `kb-env.json`（权限 `chmod 600`）；有其他路径时把 `--env` 后的路径换成实际绝对路径。查询直接读取登记信息和日志，无需同步 Git。

**找到目标应用和实例。** 已知系统和应用 ID 时直接运行第二条。只有应用名、仓库名或业务描述时，第一条列出可见的系统、应用及其关联仓库。第二条返回该应用的来源 ID、用途、读取方式以及是否支持请求号或业务单号筛选。用返回的实际值替换下方示例。

```sh
python3 -B .agents/skills/knowledge-log-analysis/scripts/diagnostics.py --env kb-env.json list-log-sources
python3 -B .agents/skills/knowledge-log-analysis/scripts/diagnostics.py --env kb-env.json list-log-sources --system request-portal --application portal-api
```

**按日志实际存放的位置选择读取方式。**

| 来源列表中的 `configured_methods` | 查询参数 |
| --- | --- |
| `sftp_file` 或 `sftp_directory`，要查 Linux 实例上的文件 | 加 `--sftp` |
| `https_export`，要查内网 HTTPS 已导出的快照 | 加 `--remote` |
| `local`，已将快照交给运行机 | 省略传输参数 |

同一来源可支持多种方式，`local` 仅表示支持读取本地快照。按工单的环境和来源说明选择实例；无法区分环境时先确认。登记的应用或来源为空、配置仍是模板时，说明缺哪项登记，按第 2 节接入。地址、账号与密钥位置由部署配置提供。

**执行查询。** 例如，按北京时间查 UAT 的两台 Linux 实例。两台使用同一时间窗、同一请求号，分别传入来源 ID。只有业务单号时，在支持该字段的来源上用 `--business-id` 代替 `--trace-id`，保留前导零。

```sh
python3 -B .agents/skills/knowledge-log-analysis/scripts/diagnostics.py --env kb-env.json search-logs --sftp \
  --system request-portal --application portal-api --source application --source application-b \
  --start '2026-11-24T10:00:00+08:00' --end '2026-11-24T10:30:00+08:00' \
  --trace-id trace-42 --level INFO --level WARN --level ERROR --level FATAL
```

时间要带时区，窗口左闭右开，最长 24 小时。默认只查 ERROR、FATAL；跟踪请求经过时，显式列出需要的级别。有不同读取方式的实例时分开查询，按 UTC 时间合并结果。

答复引用实例的来源 ID、事件时间、文件（有返回时）和行号。检查解析失败、截断及覆盖时段。多源检索退出码 1 时仍要读取返回的 JSON，分别说明已查到的事件与不可用的来源；退出码 2 时按提示核对参数或配置。空结果只代表所查来源和筛选条件下没有命中。远程读取失败时要说明，改查本地快照须交代材料来源与时段。

## 2. 首次登记应用日志源

在实际 `kb-env.json` 里填写 `system` 与 `apps`，再把对应应用的日志源登记到 `logs.sources.<应用ID>`。应用和日志源各取一个稳定的名字，来源说明写清环境和实例。配置属于运行账号，权限设为 `600`。两台 Linux 的完整样例（含 SFTP 连接方式和字段映射）见项目根目录的 `kb-env.example.json`。

```json
{
  "system": "request-portal",
  "apps": {
    "portal-api": {"path": "portal-api"}
  },
  "logs": {
    "storage_dir": ".kb-local/logs",
    "sources": {
      "portal-api": {
        "application": {
          "server_ip": "192.0.2.10",
          "remote_path": "/var/log/portal/application.log",
          "local_file": "application.jsonl",
          "description": "接口异常及请求跟踪；不含网关日志",
          "format": {
            "kind": "jsonl",
            "description": "UTF-8，每行一条事件；时间带时区",
            "fields": {
              "timestamp": "time",
              "level": "level",
              "trace_id": "traceId",
              "business_id": "applicationId",
              "error_code": "errorCode"
            }
          }
        }
      }
    }
  }
}
```

- 每台实例各登记一项。固定文件模式填写实际文件，轮转文件按第 8 节登记目录和命名规则。
- 支持 JSONL 顶层字段或 `kind: "delimited"` 的分隔日志：设置 `delimiter` 为竖线或制表符，字段值改成从 **0** 开始的列号。两种格式都要求时间带时区，例如 `2026-11-24T10:00:00+08:00`。暂无多行堆栈和 Logback 自由格式直读；先让导出端标准化。
- 日志由获准在内网运行的采集或导出端脱敏后放到 `<storage.logs>/<系统ID>/<应用ID>/<local_file>`。使用稳定的快照，文件权限 `600`，目录仅给运行账号读写。当前一份快照上限 8 MiB、单行上限 64 KiB。不要把实时日志文件或整个日志目录挂给模型。快照按运行环境的留存要求清理，不放进代码仓库或发布包。
- 可选字段包括请求号、业务单号（`business_id`）、错误码、日志类名和异常类型。只映射允许返回的定位字段。例如在申请系统里，`trace_id` 用于跨实例归并，`business_id` 可以取日志中实际记录的申请号。不传日志正文、完整报文或堆栈。

## 3. 运行机如何接入

脚本集中运行在能访问这些端点的内网 Linux 或 macOS 上。日志服务器提供 SFTP 文件读取，已有 HTTPS 导出或本地快照也可使用。只登记 IP 和路径时默认读取本地快照，远程读取需要配置对应传输方式并在命令中选择。需要核对部署版本和覆盖时段时，附第 4 节的采集清单。

需要核对数据时，由运行机通过独立的 `query-db` 查已登记的连接。先确认日志环境、业务单号与数据库字段的对应关系。Oracle 连接参数、只读账号和受支持的 SQL 见[数据库手册](DATABASE-QUERY.md#oracle-19c-配置及验证)。

## 4. 采集凭条：把日志、实例、时段和部署版本对应起来

内网采集端负责导出和脱敏。它把选定日志源的分段合成现有的本地快照，并提供一份采集清单；日志底座不从日志首尾时间反推覆盖范围。有日志轮转时，分别记录已成功导出的轮转段和当前段。**中间缺段就留空，不要把两段合并成一个连续区间。**

采集或运维账号先把快照放到配置的本地位置，再用 `register-log-export` 登记凭条。清单文件也须仅该账号可读（`chmod 600`）。例如：

```json
{
  "system": "request-portal",
  "application": "portal-api",
  "source": "application",
  "server_ip": "192.0.2.10",
  "remote_path": "/var/log/portal/application.log",
  "sha256": "<导出后快照的完整 SHA-256>",
  "environment": "pilot",
  "instance": "node-1",
  "collected_at": "2026-11-24T02:35:00Z",
  "segments": [
    {"start": "2026-11-24T01:30:00Z", "end": "2026-11-24T02:03:00Z", "kind": "rotated"},
    {"start": "2026-11-24T02:07:00Z", "end": "2026-11-24T02:35:00Z", "kind": "active"}
  ],
  "deployed_commits": {}
}
```

- `sha256` 填 64 位小写十六进制值。分段采用左闭右开；示例中 **02:03–02:07 UTC 未覆盖**。部署版本可确认时，在 `deployed_commits` 填「配置的仓库 ID → 完整 Git 提交号」，未知用空对象；不要用当前主干代填。
- 凭条绑定范围、日志来源配置和快照内容。管理员负责确认清单真实来自获准的采集流程；程序只校验一致性，不验证清单所声明的远端身份或部署事实。
- 报告区分事件时间和采集时间。使用凭条时，超出已声明的覆盖范围、有缺段或存在无法解析行，均报告为部分覆盖；即使显示 `declared_covered`，也只代表导出方声明覆盖该窗口，不证明线上没有其他日志。
- 输出不带主机地址、远端路径或凭据。返回本地快照 SHA-256、行号、环境、实例、采集时间和可用的部署提交。

```sh
python3 -B .agents/skills/knowledge-log-analysis/scripts/diagnostics.py --env kb-env.json register-log-export \
  --system request-portal --application portal-api --source application \
  --manifest ./private/export-manifest.json
```

查这一份已登记的本地快照时，向 `search-logs` 传一个 `--source` 和对应的 `--receipt-id`。凭条只适用于该来源的本地快照。遇到校验错误时报告错误，保留查询范围和失败原因。

## 5. 如何验证能区分代码和数据问题

用相同的 `RECORD_MISSING` 错误做三个对照，只改变能区分原因的证据：

| 对照 | 补充证据 | 应得结论 |
| --- | --- | --- |
| 查错条件 | 已部署源码用错查询字段，按正确键能查到、按错误键查不到 | 代码问题（指出哪一行、哪一个条件） |
| 同一环境在事发时无记录 | 已部署源码查询条件正确，对应环境的事发时点快照也没有记录 | 数据缺失（只限已核对的键和快照，形成原因仍待查） |
| 在其他环境查不到 | 正确查询条件，但零行结果来自其他环境或过期快照 | 证据不足，不能断定数据缺失 |

尚未接入真实内网日志服务或数据库。这里的数据库步骤仅使用合成 SQLite 结果，不是生产查询。真实环境应先从一个已获准的应用和日志源开始。

本机复验：把三个合成对照的检索结果、固定源码和 SQLite 校验摘要交给 Codex GPT-6 Luna，三例分别判成代码问题、数据缺失、证据不足。另用程序核对了三例的日志行号、快照 SHA-256、源码提交和查询条件行号。这个复验验证的是给定证据下的判断，没有验证 Agent 自行采集或取证。

## 6. 通过 HTTPS 远程查已导出的日志

适合内网已有日志导出流程的情况。采集方把**一份脱敏快照**和第 4 节的**采集清单 JSON**放到同一个获准的 HTTPS 服务上，例如已有的受控文件服务。解析仍按应用配置中的格式，不用换日志格式。日志底座只读取这两个固定地址，不会 SSH 到应用主机，也不直接查询 Kibana/ES 的实时索引。

在要启用的日志源内添加：

```json
"remote_export": {
  "snapshot_url": "https://logs.intra.example/portal/application.jsonl",
  "manifest_url": "https://logs.intra.example/portal/export-manifest.json",
  "token_env": "PORTAL_LOG_READ_TOKEN"
}
```

- 只配获准的只读导出地址，不能配任意 URL、查询参数或用户名密码。可选的 `token_env` 只填变量名，值由内网运行账号注入；不要发给模型，不要写进配置。HTTPS 服务必须用受信任证书，私有 CA 由运行环境配置。
- 同步发布清单和快照。若正在轮换、清单和文件不是一批，SHA-256 校验会拒绝，不退回旧的本地文件。导出端需保留原批次，排查结果里的哈希和行号才可复核。程序不在本地保存已下载的日志。
- 先跑一份小切片。工具仍只有 24 小时查询窗口、每次 8 MiB 日志上限和 16 KiB 清单上限。用户选时间和请求号，工具在取到的快照中筛选；不会让远端按任意窗口现取数据。以清单的覆盖区间为准；空结果不等于线上没发过。

```sh
python3 -B .agents/skills/knowledge-log-analysis/scripts/diagnostics.py --env kb-env.json search-logs --remote \
  --system request-portal --application portal-api --source application \
  --start '2026-11-24T10:00:00+08:00' --end '2026-11-24T10:30:00+08:00' \
  --trace-id trace-42
```

## 7. 通过 SSH 的只读 SFTP 查单个文件

在要启用的日志源内添加这一段。主机沿用该日志源的 `server_ip`，直接查原文件时沿用原来的 `remote_path`。

```json
"sftp_export": {
  "username": "logreader",
  "port": 22,
  "identity_env": "PORTAL_LOG_KEY_PATH",
  "known_hosts_env": "PORTAL_LOG_KNOWN_HOSTS_PATH"
}
```

- 部署侧用 Linux/macOS 的 OpenSSH（`/usr/bin/sftp` 和 `/usr/bin/ssh`）。用单独的只读账号和密钥，只允许读取获准的日志范围；可由运维将账号限制为只读 SFTP 子系统。两个环境变量只装本机密钥与可信 `known_hosts` 文件的绝对路径（不含空格），不装密码。主机公钥由运维通过可信渠道确认；不能跳过主机校验。客户端不使用个人 SSH 配置、交互密码、SSH agent 或跳板机。
- 每次只取配置中一个明确的小文件，不扫描目录，不执行远程命令，也不会按查询窗口在服务器上做 `grep`。下载最多 8 MiB，临时文件在完成后清理；超限时先让运维提供按窗口裁剪的切片。大日志、轮转或正在追加的实时文件，推荐导出稳定切片。
- 若要核对实例、部署版本和轮转覆盖，在 `sftp_export` 同时增加 `snapshot_path` 和 `manifest_path`，填两个明确的服务器路径；清单使用第 4 节格式。仅查原文件时只报告读到的内容，不能证明整个窗口都被覆盖。
- 支持已说明的 JSONL 或分隔文本。如果现场日志是常见的多行 Logback 堆栈，需要先按脱敏样例适配或由运维导出成结构化切片。

```sh
python3 -B .agents/skills/knowledge-log-analysis/scripts/diagnostics.py --env kb-env.json search-logs --sftp \
  --system request-portal --application portal-api --source application \
  --start '2026-11-24T10:00:00+08:00' --end '2026-11-24T10:30:00+08:00' \
  --trace-id trace-42
```

## 8. 只知道目录和命名规则时

不需要把每个文件写进配置，也不用复制一套 Skill。保留第 7 节的账号和认证配置，把日志源的 `remote_path` 改成获准的**目录**，在同一日志源的 `sftp_export` 下加：

```json
"file_discovery": {
  "active_name": "portal.log",
  "rolled_pattern": "portal.{date}.{seq}.log.gz",
  "date_format": "yyyy-MM-dd",
  "timezone": "Asia/Shanghai"
}
```

- `active_name` 可选；`{date}` 支持 `yyyy-MM-dd`、`yyyyMMdd`，`{seq}` 可选，只匹配 1 到 6 位数字。支持明文或 `.gz` 轮转文件。以上规则说的是**文件名用的日期和时区**，不是日志事件的时区。
- 仍然用 `search-logs --sftp`。按指定时间窗列一层获准的目录并筛出候选，不递归，不执行远程 shell。目录模式与固定快照／凭条模式二选一。
- 最多读取 6 个文件，下载和解压后的总字节数分别限 8 MiB；超限时明确报错，不悄悄跳过文件。当前文件太大时用运维裁剪的导出。每条命中带文件名、行号和原文件 SHA-256；压缩文件的行号是解压后的行号。
- 文件命名不一定表示事件实际覆盖区间，尤其是在午夜轮转时。目录模式只报告匹配到的文件，完整覆盖标为未知。若轮转文件名用的是**切走当天**而不是事件当天，试点时应校准日期口径；当前不会自动补查相邻日期。空结果不代表该时间没有异常。

## 9. 一个应用有多份日志时

同一应用下的 `log_sources` 可以分别登记业务、错误、访问或批任务日志。同一目录的不同文件名也可以分成不同日志源；每个源有自己的目录、轮转规则、文件格式和用途说明。不在 Skill 里写系统名或路径。

同一应用部署在两台 Linux 上时，可分别登记为 `application` 和 `application-b`，按实例填写 IP、远程文件、登录信息和不同的本地快照名。第 1 节给出列出来源和同时查询两台的完整命令；查询通过 SFTP 读取时，两项均需具备第 7 节的连接配置。

每个来源先按请求号、业务单号等条件匹配，再按事件时间保留最早的 `--limit` 条。轮转文件也参与同一次排序。多源结果的 `events` 再按 UTC 时间合并，每条标明来源和行号。`sources` 保留各源的总命中数、截断、解析失败行数和可用的覆盖信息。某台读取失败或缺少本次筛选所需的字段时标为 `unavailable`，其他台仍返回结果。多源检索全部读取成功退出码为 0，部分或全部来源不可用为 1，参数或范围错误为 2。本地快照、HTTPS 和 SFTP 均可重复传 `--source`，同一次选择一种传输方式。

## 10. 需要查询数据库时

日志检索不会自动查库。用户明确要求并确认应用、环境及关联键后，可用独立的 [只读 SQL 工具](DATABASE-QUERY.md) 在已登记的 SQLite 数据快照或 Oracle 19c 只读连接上验证疑点，无需预先登记每条 SQL。查询观察时间不是故障时间；Oracle 连接需要在部署环境单独验收。
