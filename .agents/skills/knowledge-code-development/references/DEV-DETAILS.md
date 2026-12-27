# 按需求开发前查与交付细则（按需查阅）

本文件承接 [knowledge-code-development](../SKILL.md) 的开发前核对、单测边界与知识反哺细则，按需查阅。

## 一、动手前五步核对

1. **定下隐性规格与渠道安全做法**：命中[隐性规格清单](../../knowledge-requirement-review/references/IMPLICIT-SPEC-CHECKLIST.md)时，动手前明确排序字段与兜底主键、文件名日期口径、舍入方式及对外接口第 8 节服务端归属校验/验签/幂等/脱敏：需求已写照做，未写沿用同类现行约定并在交付说明，影响验收又无约定的列待确认不自行拍板。
2. **较大需求先拆任务**：按[批量与拆分细则](../../knowledge-requirement-review/references/BATCH-AND-SPLIT.md)拆为可独立完成和验收的任务，标明承接条款及 DDL、配置、调度注册、目录权限等非编码任务。
3. **查业务知识定位与防旧坑**：先看 `<系统>-knowledge/architecture.md` 顶部速查表按需读命中专篇；本地 CLI 可对计划修改文件运行 `python3 -B kb_check.py --env kb-env.json affected --file <应用>/<路径>`（无 `kb-env.json` 传 `--skill ... --apps ...`），核对「必守不变量 / 常见坑」与跨功能公共机制红线。
4. **反查调用方爆炸半径与只读核对库表**：改动公共方法签名/返回值/异常、DTO、枚举或共享工具前，先全仓（含关联应用）反查未改动调用方确认无破坏性回归；若关联兄弟应用仅在 `MASTER` 盘上检出 `master` 稳定版，须核对其对应 `DEV-*`/`UAT` 配套分支（无配套分支则对照 `master`）；涉 SQL 过滤、配置表码值或可空字段且具备 `wf_diag_describe_db`/`wf_diag_query_db` 时，按分支约束（`DEV*→UAT`、`SIT*→对应SIT`、`UAT→UAT`）只读核对列可空性与小配置表真实码值分布（严禁无索引全扫大表）。
5. **守住生产编码红线**：SQL 避开 `!=`/`<>` 漏历史 `NULL`、`NOT IN` 子查询含 `NULL` 归零与 `LEFT JOIN` 过滤误放 `WHERE`；配置表/枚举映射必留未知值兜底；Apollo 配置必设安全默认值且热更新参数配齐刷新机制；发 MQ 须放在数据库事务提交后（`afterCommit`/本地消息表）且消费端必幂等；滚动发布兼容 N-1 老版本。

## 二、单测与交付自查表

- **单测边界**：修缺陷先复现再修复重跑；涉锁/事务/重试/资源申请时覆盖空数据极快早返回、异常分支与资源释放；涉 SQL/配置码值/Apollo/MQ 时补充历史 `NULL`/空串、未知码值、配置缺省值与重复消费用例；涉排序、文件命名与格式、舍入、日期边界时断言具体结果（如同值次序、跨零点文件名）；提交前按[深度推演标尺](../../knowledge-requirement-review/references/REVIEW-DEPTH-GUIDE.md)选 2~3 组极端样本快速干跑自检。环境不具备时明确报告未验证项。
- **条款实现自查表**：每个条款一行，列明实现位置、覆盖单测、隐性规格做法与依据（需求原文 / 沿用现行约定 / 待确认编号），未实现条款写明原因。
- **知识反哺**：改动完成后对修改文件运行 `kb_check.py affected` 列出受影响文档提醒由 `knowledge-build` 增量更新，并运行 `kb_check.py check` 确认无锚点失效。
