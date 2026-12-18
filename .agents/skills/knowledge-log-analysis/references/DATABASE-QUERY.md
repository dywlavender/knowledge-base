# 只读数据库查询

在 `kb-env.json` 的 `databases` 中按应用和环境登记唯一连接。使用专用只读账号，限定可见业务对象。配置 `password` 或 `password_env`。私有配置在 Unix 上设为 600，在 Windows 上限制为桥接运行账号可读。

- `oracle19c` 使用 `oracledb` Thin。`service_name` 与 `sid` 二选一。默认 TCP 1521 明文传输，仅限可信网络。启用 TLS 时显式配置 `protocol` 为 `tcps`，默认 2484，使用系统信任或 `ca_file` / `ca_file_env`。
- `oceanbase_oracle` 默认用 `pymysql_ob`（`python -m pip install PyMySQL`）。先验证 Oracle 租户的连接、只读事务、字典查询和参数绑定。若不兼容，显式指定 `"driver": "jaydebeapi"`，使用 JayDeBeApi、JPype1、JDK 和 [OceanBase Connector/J](https://en.oceanbase.com/docs/common-oceanbase-connector-j-en-10000000001092963)。填写 `jdbc_jar` 或 `jdbc_jar_env`，相对路径从配置文件所在目录解析。默认端口 2883，账号可写成 `USER@TENANT#CLUSTER`。可选 `schema`。`oracledb_thick` 只在已验证 OBCI 兼容后显式选用，需 `lib_dir` 和 `service_name`。驱动不会自动切换。

```sh
diag=.agents/skills/knowledge-log-analysis/scripts/diagnostics.py
python3 -B "$diag" --env kb-env.json describe-db --application loan-api --environment uat --schema APP --table APPLICATIONS
echo '{"sql":"SELECT STATUS FROM APP.APPLICATIONS WHERE APP_ID=:id","params":{"id":"A-1"}}' | python3 -B "$diag" --env kb-env.json query-db --application loan-api --environment uat
```

省略表名可列出授权对象。仅支持单条 SELECT 或非递归 WITH 查询。使用 OWNER.TABLE、显式 JOIN 和命名参数，禁止注释、写入和加锁。只读事务设置失败时终止。最多 16 个对象、32 列、100 行（默认 30），单字段最多 1 KiB，行数据预算 64 KiB。审计记录查询范围、状态、表和行数，不存 SQL、绑定值或结果。请同时在数据库侧配置查询资源限制。

### 将 Oracle 业务时间与日志对齐

先用 `describe-db` 确认实际列名与类型。若业务发生时间是 `TIMESTAMP WITH TIME ZONE`，可在库端用 `TO_CHAR` 将偏移和时间一起返回。下面以 `EVENT_TIME` 为例。驱动默认把这类列读成不带时区的日期时间对象。[驱动的时间类型说明](https://python-oracledb.readthedocs.io/en/stable/user_guide/sql_execution.html) · [Oracle 19c 时间格式](https://docs.oracle.com/en/database/oracle/oracle-database/19/sqlrf/TO_CHAR-datetime.html)

```sh
python3 -B .agents/skills/knowledge-log-analysis/scripts/diagnostics.py --env kb-env.json query-db --application loan-api \
  --environment uat <<'JSON'
{"sql":"SELECT TO_CHAR(EVENT_TIME, :fmt) AS EVENT_TIME_OFFSET FROM APP.APPLICATIONS WHERE APP_ID=:id","params":{"id":"A-1","fmt":"YYYY-MM-DD\"T\"HH24:MI:SS.FF6TZH:TZM"}}
JSON
```

在 19c 测试库用一笔时间已知的申请验收。例如库端返回 `2026-11-24T10:01:00.000000+08:00`，应与日志中的 `2026-11-24T02:01:00Z` 对齐。`observation_utc` 记录本次查库时间。若业务列是 `DATE` 或普通 `TIMESTAMP`，先核实写入方采用的时区。若是 `TIMESTAMP WITH LOCAL TIME ZONE`，核实查询会话时区，按会话口径解释结果。

参考：[Oracle 19c SELECT 权限](https://docs.oracle.com/en/database/oracle/oracle-database/19/sqlrf/SELECT.html)、[Oracle 19c 数据字典授权](https://docs.oracle.com/en/database/oracle/oracle-database/19/refrn/ALL_TAB_PRIVS.html)、[Oracle 19c 只读事务](https://docs.oracle.com/en/database/oracle/oracle-database/19/sqlrf/SET-TRANSACTION.html)、[python-oracledb 连接参数](https://python-oracledb.readthedocs.io/en/latest/api_manual/connect_params.html)。
