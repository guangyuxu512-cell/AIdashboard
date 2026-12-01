# 抖店会话失效识别 Gate 2

- 候选基线 `dcd442c7c9ce4d47f213acd52312eed31e5112f4`；Gate 1 候选分支 `hotfix/worker-account-login-20261202`。
- 已独立审阅与 dev 的差异：仅追加两条明确的未登录文案、版本、测试和文档；网络异常、HTTP 403、未知业务消息均不作为失效。预检领取、执行和回传代码未改。
- Integration 工作树暂存 no-ff 合并后，Windows Worker 全量离线测试通过。无数据库、端口或 Migration 变更，因此本次不启动 Integration 服务或写数据库。
- RPA Chrome 恢复使用独立候选和发布流程；必须先于 Worker 更新。自动化2号上 Chrome 店铺的真实后台恢复，以及更新后商品库预检，仍需生产实际核验。本记录不将离线测试表述为真实设备验收。
