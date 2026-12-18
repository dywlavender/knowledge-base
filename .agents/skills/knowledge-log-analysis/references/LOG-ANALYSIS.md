# SSH 日志检索

从仓库根目录运行，替换应用和节点。配置见 `kb-env.example.json` 中的 `logs.sources.<应用>.<节点>`。安装 `paramiko`，使用仅可读目标目录的 Linux 账号。目标机需提供 GNU find、grep、zgrep、gzip、sed、tail 和 sh。默认连接超时 6 秒，单命令 15 秒。

```sh
diag=.agents/skills/knowledge-log-analysis/scripts/diagnostics.py
python3 -B "$diag" --env kb-env.json list-log-sources --environment uat
python3 -B "$diag" --env kb-env.json list-log-files --application loan-api --source uat-node1 --file-pattern '*.log*'
python3 -B "$diag" --env kb-env.json search-logs --application loan-api --source uat-node1 --source uat-node2 --keyword LOAN202601 --after-lines 35
python3 -B "$diag" --env kb-env.json read-log-lines --application loan-api --source uat-node1 --file app.log --start-line 120 --line-count 50
```

- `log_dir` 为 Linux 绝对路径，仅读第一层普通文件。`file_globs` 默认匹配 `*.log` 和 `*.log.*`。`file_pattern` 只能缩小范围。文件列表按修改时间倒序，最多 50 个。严格校验主机时填写 `strict_host_key_checking: true` 和 `known_hosts_file`，默认关闭校验，生产环境请预先核验主机并开启。
- 搜索支持 1 至 20 个节点，工具传 `sources` 数组。每节点默认扫最新 5 个文件，最多 10 个。默认字面搜索，关键词最多 200 字符。`--mode regex` 使用扩展正则，最多 120 字符。可加 `--ignore-case`。每节点默认 20 次命中，最多 100 次。前后文默认 2 和 10 行，最多 20 和 50 行。
- 按行读取也可单独传 `--tail-lines 50`。每次默认 80 行，最多 200 行。节点内容上限 128 KiB，合计 384 KiB。只在本机记录审计事件。
- 退出码 0 表示已查询，1 表示部分或全部节点不可用，2 表示配置、参数或依赖错误。区分节点无命中、不可达、文件未扫和截断。只引用排查必需的脱敏片段。
