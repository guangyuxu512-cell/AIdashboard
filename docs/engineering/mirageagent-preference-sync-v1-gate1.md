# MirageAgent 卡片配置同步 Gate 1

- 基线 Green dev `cf2329b15b42a3a3729a4e6d59f9896fc3190c14`，本 Feature 只涉及账号级的看板卡片设置。页面既有布局、主题、业务汇总和 AI 上报逻辑不变。
- 个人 Cookie 身份保存云端配置，乐观版本保护并发；旧浏览器的非默认本机配置只在云端空记录时导入。无配置的新浏览器读取不写入默认值，已有云端配置优先、原本机差异备份。接口契约及冲突、网络失败行为见 `mirageagent-preference-sync-v1-contract.md`。
- 单一 Slot `20261206_0064` 在业务库新增个人配置表，回退保留该表和数据；不修改现有用户、任务、商品或汇总事实。生产必须先备份并验收迁移，不能降级删除用户偏好。
- 本机内存数据库使用真实人员登录 Cookie 验证同账号跨会话、不同账号隔离、未登录、CSRF、并发版本冲突和异常输入。看板构建、TypeScript、所改文件 ESLint 通过；隔离 Playwright 真实构建 20 项通过，含双浏览器、旧配置导入、另一台先打开、网络失败、版本冲突及原有自动刷新和布局回归。
- 本机未发现可用的隔离 PostgreSQL；新增并发测试在 CI 独立 PostgreSQL `control_center_feat_watchdog_reporting` 执行。本机为明确未运行。候选的精确 GitHub CI、PostgreSQL 结果及 Integration Gate 2 均待后续确认，不能据此宣布上线。
