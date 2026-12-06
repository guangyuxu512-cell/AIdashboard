# MirageAgent 卡片配置同步

看板的卡片显示、顺序、隐藏和分组/店铺置顶按登录用户保存，不按电脑保存。用户使用已有人员登录 Cookie；接口从认证身份确定 user_id，不能由调用方指定其他用户，AI Token 不可操作此个人设置。

`GET /api/v1/users/me/overview-preferences` 返回 `{version, preferences}`；没有云端设置时 version 为 0、preferences 为 null，读取不写入默认值。`PUT` 接收 `{expectedVersion, preferences}` 并返回新版本；提交时版本不一致返回 409，前端同步后提示重新操作。每个区域包含 `order`、`hidden`、`trackHidden`、`pinned` 数组，五个区域为 `operations`、`library`、`afterSales`、`listing`、`actors`。接口禁止其他字段并限制每个数组及 ID 长度。

旧版本只把配置保存在浏览器 `mirgeagent.cards.v1.<userId>`。云端尚无设置时，首个有非默认旧配置的浏览器按版本 0 原子导入；另一台电脑的默认配置不会抢先写入。云端已有配置时以云端为准，并将有差异的本机旧配置保存在同一浏览器的 `.before-cloud-sync` 备份键；不会清理该备份。网络中断或冲突时提示同步状态，不伪称保存成功。正常使用中按 30 秒及页面回到前台时重新读取。

此契约是候选设计，正式部署与迁移完成前不应表述为已上线。迁移回滚保留用户配置。

公网 `mirageagent.cn` 使用独立的严格白名单。发布时应先完成备份、核对正在运行的版本，并使用本次已验收配置与 `scripts/deploy-mirageagent-preferences-vhost.sh` 升级该站点入口；脚本检查既有文件与候选哈希、串行化并保留原配置，在 Nginx 检查或重载失败时恢复。生产发布后通过域名核对未登录 GET 为 401、不支持的方法被拒绝，不能仅以容器内部测试代替公网验证。
