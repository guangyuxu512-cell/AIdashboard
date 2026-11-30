# 中控旧任务派发退役 Gate 1

- 基线：Green dev `64e0e3e97287cf316d45625979e65951c716d925`。运营中心与商品库直连已经实机验收，中控仅继续提供设备身份、店铺及软件状态、签名和版本分发。
- 新增默认关闭的 `BACKEND_CENTRAL_TASK_DISPATCH_RETIRED` 开关。开启后，中央普通任务、旧商品预检通道以及旧定时不能再创建任务；已存在的幂等请求仍可读取原任务，历史回执、状态查询、设备认证、店铺映射和商品库直连接口保留。新提交返回 `CENTRAL_DISPATCH_RETIRED`，不会静默排队。
- 发布前必须确认旧中央任务已清空、运营中心直连与商品库预检可用，发布后单独打开开关。回滚先核对业务系统与旧任务状态，再关闭开关；不得同时通过两条链路重复提交。
- 验证：`python -m pytest -q tests/test_retired_central_dispatch.py tests/test_retired_central_schedules.py tests/test_worker_precheck_context_guard.py tests/test_worker_precheck_platform_retry.py` 13 项通过，覆盖新任务拒绝、历史任务幂等重放、预检授权和原平台重试契约。无 Migration Slot；测试不连接生产数据库。真实生产开关和回归仍需发布后验收。
