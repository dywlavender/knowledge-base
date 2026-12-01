# 贷款系统架构与公共机制

> 涉及应用：`loan-api`、`loan-batch` ｜ 核实日期：2026-11-30

## 系统简介与应用分工

贷款系统承接提款确认及后续贴息同步等业务，由两个本地应用协作完成：
- `loan-api/`：联机交易入口，处理业务请求并落库核心状态（如 `loan-api/src/drawdown/service.py#confirm_drawdown`）；
- `loan-batch/`：日终批处理任务与外部通知推送（如 `loan-batch/src/jobs/subsidy_sync.py#sync_subsidy_code`）。

## 公共协作与重试机制

- **联机落状态 + 批任务异步推送**：`loan-api` 负责在联机请求中落库业务主状态与待同步标记；`loan-batch` 定时扫描符合前置状态的记录完成异步外发，不在联机接口里同步阻塞调外部系统。
- **有限次重试机制**：批任务外发失败时累加尝试次数，未达上限前保持 `RETRY_WAIT` 等待下一轮重跑，达到上限（如 `loan-batch/src/jobs/subsidy_sync.py#MAX_RETRY`）后落入终态 `FAILED_FINAL` 停止自动重试。

## 按线索找代码与高频误区

- **按联机业务动作找**：先查 `loan-api/src/drawdown/` 下的联机服务实现；
- **按日终批任务 / 重试找**：先查 `loan-batch/src/jobs/` 下的任务入口与常量配置；
- **按外部接口路径找**：先查 `loan-batch/src/client/` 下的客户端封装（如 `loan-batch/src/client/core_client.py#CORE_SUBSIDY_BIND_PATH`）；
- **高频误区**：`loan-api` 只落 `subsidy_sync_status=PENDING` 并不触发实际外发，不要在联机应用里寻找核心推送 HTTP 调用。

## 共性踩坑与防复发检查

- **批任务先后时序竞态**：凡是批任务依赖另一任务或联机写入状态的链路，改代码或评审时必须核查：① 扫描条件是否同时校验业务终态与待同步标记；② 上游尚未就绪或对端暂时不可用时，是否误把可恢复异常直接打进终态；③ 调整重试上限或重放时是否保留幂等键。
