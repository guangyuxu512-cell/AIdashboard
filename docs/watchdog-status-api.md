# 软件守护状态

中控 `GET /api/v1/devices/watchdog-overview` 返回当前账号或 API Token 授权范围内的设备守护状态。AI Token 需授予此接口权限，并具备设备模块及相应设备的团队访问权限。

每个设备返回 `device_id`、`device_name`、`device_enabled`、`connection_status`、`version`、`last_seen_at` 和 `items`。`connection_status` 为 `online`、`offline` 或 `not_configured`；超过 90 秒没有收到守护上报时为 `offline`，不能推断本机软件已经退出。`items` 包含非敏感的 `id`、`name`、`kind` 和 `state`，离线时只代表最后一次上报。

设备本机守护使用设备凭证通过 `PUT /api/v1/worker/watchdog-status` 上报。该接口不允许 AI 管理 Token 冒充设备，不接收任务参数、路径、账号密码或 Session；数据只用于显示，不触发任务或修改店铺状态。
