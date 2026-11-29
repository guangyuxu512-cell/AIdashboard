# 商品库自管预检 Gate 1

- 中控目标 Green dev：`6516d943fc0ab3b98eb87cfce51ae6e03a0ea62a`；执行代码冻结于 `f2eaf25b19e7a28ce88f47db1eb044be54313f0b`，此后中控提交仅补充交接证据。完整候选以本文件所在分支的最终提交为准。
- 不新增或修改中控 Migration，Migration Slot：无。中控独立 Feature PostgreSQL 用于合成店铺和授权测试；`control_center_integration` 只读验证三个接口。商品库采用既有持久 SQLite 缓存和既有 PostgreSQL 队列，无新库、新表或迁移。
- 商品库持有预检队列，按已授权的在线设备和本机店铺映射分配；执行端从商品库领取、获取纯算签名并直接回传。中控只返回授权设备、店铺映射和旧任务是否还在处理，不接收新任务正文、结果或店铺 Session。
- 每台设备并发不超过 5 家店；同一平台店铺跨设备合计最多 3 个请求。明确失效才换会话，网络故障不标记为失效；租约期内不会重复领取，结果按商品版本与回执幂等保存。租约过期后的恢复可能重复只读平台请求，但不能重复写入或覆盖新商品版本。
- 兼容期保留原任务接口和旧执行端。直接派发默认关闭；旧任务未确认时新派发等待。新任务执行中回退时先停止新领取、允许原结果重放，旧派发等待新任务完成。若设备在结果提交期间永久离线，保留对应结果和租约证据，避免猜测性重复执行。
- 每批直接预检后留出已有独占任务的执行机会；本机仍有未送达的直接结果时先重试回执，不再领取新的直接预检，不阻断其他任务。执行底座和 RPA 更新也等待回执送达。
- 验证范围：执行端 348 项、中控后端默认回归 459 项通过；中控隔离 PostgreSQL 映射及旧任务状态测试通过，Integration 数据库只读接口 smoke 通过。商品库后端 375 项及隔离 PostgreSQL 53 项通过，Windows 缺少创建符号链接权限的 1 项留待 Linux CI。5 设备／75 个并发领取、切换回退和结果重放在隔离环境通过。
- 排队性能：10 万条纯内存模拟队列按既有 SQLite 主键取队首；本机领取 75 项由约 10 秒降至约 0.05 秒，不代表网络或平台响应时间。明确失效的会话只对当前设备暂缓选择，其他设备可立即接手；同时验证指定店铺任务与普通队列按时间顺序领取。
- 跨项目模拟使用实际签名能力包与商品库 HTTP 接口，完成直领、纯算签名、本机平台请求和回传；领取后中控心跳返回 503 时任务仍完成。75 个纯算签名在本机模拟中约 0.21 秒，不代表平台端耗时。生产和真实平台验收另行记录。
- 直连路由通过设备 Token 认证，不继承网页 Basic 或局域网限制；商品库 API 拒绝未授权设备及不匹配任务的令牌。与生产相同的 Nginx 镜像在禁用外网、只用容器内回环的环境中验证 Basic 和 LAN 两种配置的设备令牌透传，其他 API 原有访问限制不变。
- 发布顺序：中控兼容接口 → 空闲时更新 RPA 内置执行底座 → 商品库兼容版本 → 确认旧任务完成后开启直接派发。保留原设备绑定、店铺资料、Session、旧版本和 Outbox；不得以代码合并或 CI 成功代替生产验收。

## 复验入口

- `worker`: `python -m pytest`；`backend`: `python -m pytest`，以及隔离 Feature PostgreSQL 上的 `test_device_shop_directory_preserves_authorized_mappings_and_legacy_list`、`test_legacy_inflight_count_waits_for_receipt_and_excludes_terminal`。
- 商品库 `backend`: `python -m pytest` 和隔离 PostgreSQL 的 `python -m pytest -m integration`；`python scripts/test_web_configuration.py` 验证网关配置。Linux GitHub CI 覆盖本机权限不足的符号链接用例。
- Integration 只读 smoke 覆盖 `/worker-prechecks/shops`、`/worker-prechecks/device-shops`、`/worker-prechecks/inflight`；受限授权与多店映射使用合成数据验证。真实平台及生产设备直连预检未在 Gate 1 执行。
