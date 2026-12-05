# MirageAgent 中控明细与 AI 管理 Gate 1

- 目标以中控 Green dev `5431487a893e9f8c38d410794b512663ad7131d2` 为基线。候选为对应 PR 的精确提交。
- 范围为大屏两处参考稿弹窗、现有设备状态模型复用、AI 岗位与主对话桥接、旧任务入口隐藏。数据库、Migration Slot、任务执行器与商品库预检均无变更。
- 上游依赖 [AI Hub PR #7](https://github.com/guangyuxu512-cell/muse-api/pull/7)，候选 `c81590fbd8147bfed9c5c37a0e559425896ff98b`。仅新增专用管理员接口；比特同步和历史 API 保持兼容。
- 本机验证使用 Real 前端构建和隔离 HTTP 夹具。Playwright 大屏 14 项通过，覆盖参考宽度与比例、手机宽度、设备父子状态、异常筛选、查询刷新、岗位关联、消息和回执、处理中流光、旧版常驻页面刷新。前端导航与设备模型定向 13 项通过。
- 后端 `pytest tests/test_ai_management.py tests/test_reporting_overview.py tests/test_sourcing_device_bindings.py -q -p no:cacheprovider` 8 项通过，覆盖人类超级账号、拒绝 API Token 与跨站发送、凭据字段过滤、错误区分。Hub 本机 `python -m unittest discover -s tests -q` 运行 78 项，1 项可选 MCP SDK 跳过。用合成账号验证并发读取、重复提交、状态与绑定变更。
- 发布先验证 Hub 管理适配器和 TLS，使用现有安全凭据从中控后端连接。再发布中控包和受限大屏 vhost。配置仅允许列明的只读请求和消息提交；发布失败时恢复上一个 vhost 与镜像，保留业务数据和在途任务回执。回退 Hub 前先确认没有正在执行的任务。
- 独立候选阶段未操作正式账号或发送真实对话，也未部署；需核对服务器配置、真实账号只读目录与会话状态，再发布验收。
