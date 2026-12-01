# 动态只读 SQL

支持已登记的 **SQLite 快照**和 **Oracle 19c 适配器**。Oracle 现场接入直接看[连接配置与查询](#oracle-19c-配置及验证)。本地模拟已验证工作流，实际 19c 测试库仍需核验驱动、TCPS 和库端对象授权。

## 配一次

1. 先在 `kb-env.json` 的 `apps` 中登记应用目录（如 `loan-api`）。
2. 在同一份 `kb-env.json` 的顶层 `databases` 中登记只读连接，下面仅是模拟配置：

```json
"databases": {
  "loan-diagnostic-ro": {
    "engine": "sqlite_snapshot",
    "app": "loan-api",
    "environment": "fixture",
    "snapshot_file": "requests.sqlite"
  }
}
```

3. 新配置可省略 `tables`，发现批准快照中的普通主库表和普通列；已有 `tables` 会保持原限制，不会自动放宽。自动发现不含虚拟表、视图或生成列，且只支持普通标识符。由管理员把不含不必要敏感数据的稳定 SQLite 导出放进 `storage.logs` 下的 `database-snapshots/`。文件须为当前执行账号所有、`chmod 600`、普通单文件、不超过 8 MiB。先做好独立导出，不要直接复制活动数据库或 WAL 文件。使用 Python 3.11+ 且 SQLite 3.37+。未配置对应连接的应用不会查库。不要把可编辑的配置、快照目录或 DB 凭据交给不受信任的 Agent；同一 OS 账号下的任意 shell 并不受这个 CLI 的约束。

## 如何使用

对 Codex 或其他 Agent 说：「用日志排查 Skill，先查这个请求的异常，再按已确认的申请号，在 **fixture** 环境只读核对申请状态。分别给出日志证据和数据库结果。」需要明确是哪套系统、应用和环境。先用 `describe-db` 列表；加 `--table applications` 查看字段声明类型、主键和可见的已声明外键。不臆造 SQLite 没有存储的结构化注释，也不按同名字段猜关联。再用 `query-db` 执行查询。

```sh
python3 -B .agents/skills/knowledge-log-analysis/scripts/diagnostics.py --env kb-env.json describe-db \
  --system request-portal --application portal-api --environment fixture

python3 -B .agents/skills/knowledge-log-analysis/scripts/diagnostics.py --env kb-env.json query-db \
  --system request-portal --application portal-api --environment fixture <<'JSON'
{"sql":"SELECT status FROM applications WHERE app_id = :id","params":{"id":"A-1"}}
JSON
```

支持单条 `SELECT`、只读 CTE、JOIN 和聚合。不要把请求号拼进 SQL，使用命名绑定参数。工具先对授权表列生成独立临时副本，SQLite 本身的授权回调阻止读写越界。DML、DDL、多语句、管理语句和未允许的函数均不能执行。查询只反映投影后的数据，不复刻原库约束、索引或排序规则；避免依赖原库的隐式连接列或排序规则。默认 30 行，最多 100 行；结果另有体积和执行时间限制。审计保存查询 ID、执行账号、时间、范围和结果状态，不保存正文、参数或结果值；这是本地记录，不是防篡改审计。

回答时区分「报错当时」与「查询时读到这份快照」。返回查询 ID 和原快照哈希。没有可信的快照采集时间或历史记录，就不能用一次查询的空结果证明事发时没有数据。日志没有可信关联键时也不要强行关联。

SQLite 安全机制参考：[SQLite 授权回调](https://www.sqlite.org/c3ref/set_authorizer.html)、[SQLite URI 只读模式](https://www.sqlite.org/uri.html)。


## Oracle 19c 配置及验证

配置同样在 `kb-env.json` 的 `databases` 中（无需配置 `logs` 也可只查库）。示例：

```json
"loan-uat-ro": {
  "engine": "oracle19c",
  "app": "loan-api",
  "environment": "uat",
  "host": "oracle-uat.example.test",
  "port": 2484,
  "service_name": "loan_uat.example.test",
  "username": "LOAN_DIAG_RO",
  "password_env": "LOAN_ORACLE_PASSWORD",
  "ca_file_env": "LOAN_ORACLE_CA_FILE"
}
```

连接按服务名与 TCPS 监听建立，默认端口为 2484。只有普通 TCP 监听、其他 Oracle 大版本或必须用客户端钱包的环境需另行适配。内部 CA 文件无法加载时命令会指出本机信任配置；驱动返回 Oracle 或 DPY 错误码时保留该码，供 DBA 区分监听、服务、授权或 SQL 问题。[驱动错误码说明](https://python-oracledb.readthedocs.io/en/stable/user_guide/exception_handling.html)

- 运行端使用可访问授权数据库的 Linux/macOS，安装可用于该 OS、架构、Python 版本的 `oracledb` 26.2 系列（导入名 `oracledb`，官方驱动 python-oracledb）。在互联网隔离环境，用匹配平台的 wheel 和依赖从本地目录安装，例如 `python3 -m pip install --no-index --find-links ./wheels 'oracledb>=26.2,<27'`。基础包不需要驱动；候选包不捆绑 wheel。这里使用 Thin 模式、TCPS 和服务器证书校验，不支持明文 TCP 或仅支持 Thick 的现场连接；如要求 mTLS 客户端钱包，先由 DBA 按现场模式配置并验证，不把它当作已支持。可省略 CA 文件引用来用系统信任；若引用由内部 CA 签发的服务证书，就用宿主的可信 CA 文件路径。
- 密码仅部署端注入，不写 JSON，也不交给 Agent。生产环境的查询进程与直接供 Agent 执行任意命令的账号应隔离；否则 prompt 或 CLI 不能阻止同一账号读取其环境及凭据。
- DBA 应建专用账号，仅给连接权限与业务对象的 `READ`（可用角色管理），不用 SYS/SYSTEM、宽权限、建对象权限或对外链路。需要隐藏敏感列时，向该账号只授权对应脱敏视图。只授予可信对象：视图、列策略和数据库端逻辑如果自身会触发副作用或出网，不应授给该账号。配置不维护表列名单。查询仅接受从当前账号或启用角色获得明确对象授权的常规业务表、视图和物化视图；不使用同义词、数据库链路、外部表、PUBLIC、系统对象或全库 ANY 授权作为授权来源。
- 未给上层 AI 发送现场数据前，确认模型、工作区和数据出境/脱敏范围已获批准。客户端有超时、行数及大小限制，但不代替 DBA 给测试/共享库配置查询资源限制。输出当前观察时间，不追溯报错时的数据；无时区的 Oracle 日期按现场口径解释。
- `describe-db --schema APP --table APPLICATIONS` 读取字段类型、精度、可空、已有注释、主键/唯一键/外键；未授予目标表时，不返回其关联目标。只列授权对象时可只给 `--schema APP`，最多返回 100 个对象，超限可按 Schema 或具体表缩小，不把截断当作全库目录。

```sh
python3 -B .agents/skills/knowledge-log-analysis/scripts/diagnostics.py --env kb-env.json describe-db --system request-portal --application portal-api \
  --environment uat --schema APP --table APPLICATIONS

python3 -B .agents/skills/knowledge-log-analysis/scripts/diagnostics.py --env kb-env.json query-db --system request-portal --application portal-api \
  --environment uat <<'JSON'
{"sql":"SELECT STATUS FROM APP.APPLICATIONS WHERE APP_ID=:id","params":{"id":"A-1"}}
JSON
```

例如两台实例同一请求号的日志都指向申请号 `A-1`，且应用资料确认它对应 `APP.APPLICATIONS.APP_ID`，上面的 `:id` 就绑定 `A-1`。来源未记录业务单号时，先查清映射再查询。记录 SQL 的观察时间，数据库当前状态与故障发生时的事件分别表述。

Oracle 接受受限的动态单条 SELECT、非递归 CTE、显式 JOIN 和常见聚合；用 `OWNER.TABLE`，文本和日期放命名绑定中。第一版不支持注释、提示、自定义函数、特殊对象名、加锁或多语句。精确 NUMBER 用文本输出以保留精度。只读事务作为额外保障，不是授权替代。首次现场验收：在同版本隔离测试库查一条合成数据和一条 JOIN，核对元数据和证书；确认一个未授权对象的查询及写入请求均被拒绝，并独立核查库端账号没有写权限。

### 将 Oracle 业务时间与日志对齐

先用 `describe-db` 确认实际列名与类型。若业务发生时间是 `TIMESTAMP WITH TIME ZONE`，可在库端用 `TO_CHAR` 将偏移和时间一起返回。下面以 `EVENT_TIME` 为例。驱动默认把这类列读成不带时区的日期时间对象。[驱动的时间类型说明](https://python-oracledb.readthedocs.io/en/stable/user_guide/sql_execution.html) · [Oracle 19c 时间格式](https://docs.oracle.com/en/database/oracle/oracle-database/19/sqlrf/TO_CHAR-datetime.html)

```sh
python3 -B .agents/skills/knowledge-log-analysis/scripts/diagnostics.py --env kb-env.json query-db --system request-portal --application portal-api \
  --environment uat <<'JSON'
{"sql":"SELECT TO_CHAR(EVENT_TIME, :fmt) AS EVENT_TIME_OFFSET FROM APP.APPLICATIONS WHERE APP_ID=:id","params":{"id":"A-1","fmt":"YYYY-MM-DD\"T\"HH24:MI:SS.FF6TZH:TZM"}}
JSON
```

在 19c 测试库用一笔时间已知的申请验收。例如库端返回 `2026-11-24T10:01:00.000000+08:00`，应与日志中的 `2026-11-24T02:01:00Z` 对齐。`observation_utc` 记录本次查库时间。若业务列是 `DATE` 或普通 `TIMESTAMP`，先核实写入方采用的时区。若是 `TIMESTAMP WITH LOCAL TIME ZONE`，核实查询会话时区，按会话口径解释结果。

参考：[Oracle 19c SELECT 权限](https://docs.oracle.com/en/database/oracle/oracle-database/19/sqlrf/SELECT.html)、[Oracle 19c 数据字典授权](https://docs.oracle.com/en/database/oracle/oracle-database/19/refrn/ALL_TAB_PRIVS.html)、[Oracle 19c 只读事务](https://docs.oracle.com/en/database/oracle/oracle-database/19/sqlrf/SET-TRANSACTION.html)、[python-oracledb 连接参数](https://python-oracledb.readthedocs.io/en/latest/api_manual/connect_params.html)。
