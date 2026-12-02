# Octop 便携集成说明

更新时间：2026-12-02

## 当前基线

- Fork：zhuimeng2026-hub/capsule-cinema
- 原始上游：JuneYaooo/capsule-cinema
- main：5cae00e854a6b7940a6f0a172c7e5232dc9285ae
- 专项分支：feat/octop-portable-integration

当前 main 与原始上游复核一致，无需重复同步。

## 集成边界

capsule-cinema 保持独立仓库和独立版本。Octop 负责把用户确认后的拆解/重构方案传入工作区，并负责任务状态、取消、错误展示和成片预览。不得假定其所有能力都已有 MCP 接口。

P0A 必须先核验：

- 已有 CLI、脚本和程序化调用入口；
- VIDEO.md、breakdown.json 或其他输入协议；
- 多镜头任务映射及重新渲染入口；
- Node.js、FFmpeg、插件和模型渠道依赖；
- 是否存在现成 MCP；若无，仅增加轻量适配层；
- Apache License 2.0 及相关第三方再分发要求。

## 便携运行要求

优先采用 Octop 组件目录内的独立 Node.js/FFmpeg 运行时或经过真机验证的可执行入口，不依赖全局 PATH。是否封装为单文件 EXE 需由实际依赖和升级回滚测试决定；DLL 不是当前默认方案。

## 验收重点

普通用户权限、中文/空格路径、移动目录、无全局运行时、任务取消、镜头映射、局部素材替换、重新渲染、质量检查和结果文件回传。
