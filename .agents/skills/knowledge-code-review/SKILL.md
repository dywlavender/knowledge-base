---
name: knowledge-code-review
description: 只读评审 diff、代码行为变化与需求实现，报告有证据的缺陷和待确认项。
---

# 增量代码评审

1. 先读 diff，缺差异查[取数](references/DIFF-ACQUISITION.md)（单 `MASTER` 工作区审 `DEV*`/`SIT*`/`UAT` 先 `wf_git_use_branch`，全程用 `wf_git_*`，勿读磁盘 `master`）。改公共方法/DTO/枚举/工具须反查未改动调用方（爆炸半径）；`wf_git_grep` 须限 `repo` 与 `path`、`max_matches<=20`。有知识库且缺约定时轻搜，未命中即停。
2. 有明确需求时逐条核对。按改动选查默认值、过滤排序、分页边界、SQL 三值逻辑与历史 `NULL`/配置表码值、Apollo 配置兜底与热刷新、MQ 事务时序与幂等、滚动发版双版本兼容、状态收尾和重入，审完独立失败路径；展开见[评审细则](references/REVIEW-DETAILS.md)与[生产核查](references/PRODUCTION-CHECKLIST.md)。
3. 核对上游约束、下游兜底与既有行为。命中知识库「已知架构兜底与团队约定」且前提成立直接跳过。**涉跨应用调用/契约须查知识库并读兄弟仓（有同故事分支读该分支，无则读 `master`）**；涉库表空值/配置表码值且有 `wf_diag_*_db` 时按分支约束（`DEV*→UAT`、`SIT*→对应SIT`、`UAT→UAT`）只读实证表结构与小配置表。输出前过 3 问自证反驳关：证实本次引入回归或破坏契约才报缺陷，缺证据入待确认并附可执行核验 SQL/配置项。
4. `findings` 按影响排序，写给一线开发一眼看懂：标题≤25字大白话点故障，`location`（相对路径与行号，跨应用缺陷注明双方位置）、`impact`（1句业务后果）、`suggestion`（1-2句具体改法）、`trigger`（触发条件）和 `mechanism`（1-2句代码原因，勿重复、不抄源码）。`open_questions` 保留 `location`、`question`，加 `evidence_needed`、`check`。

只做静态评审。命中需同步的知识文档，合入后交 `knowledge-build` 修订。复审与跨应用细则见[评审细则](references/REVIEW-DETAILS.md)。
