# 统一管理入口中的上架窗口令牌

统一 Token 页面通过现有中控超级账号会话管理上架窗口。浏览器只访问同源
`/api/v1/token-management/listing/` 受限桥接；服务端从原受保护凭据文件读取
`listing` 管理密钥，经本机回环连接转给上架中转，不开放新的公网代理路径。密钥不进入页面、源码或日志。

中转仍是窗口、绑定与 AI Token 的唯一权威。现有窗口、令牌与任务无需迁移：

| 操作 | 桥接路径（相对 `/api/v1/token-management/listing/`） | 上架中转操作 |
| --- | --- | --- |
| 列出窗口 | `GET listing/admin/workers` | 只返回窗口标识、名称、配对及在线状态，不返回 AI Token |
| 创建窗口 | `POST listing/admin/workers` | 创建窗口并一次返回 AI Token 和配对码 |
| 查看令牌 | `POST listing/admin/workers/{id}/reveal-ai` | 服务端读取中转列表，只返回指定窗口 AI Token |
| 重新配对 | `POST listing/admin/workers/{id}/pair` | 更换令牌、断开旧配对，按中转规则检查在途任务 |
| 重置令牌 | `POST listing/admin/workers/{id}/rotate-ai` | 更换该窗口 AI Token |

仅人员超级账号可调用；写操作使用同源检查，响应禁止缓存；无数据库或迁移变化。
上架服务目前是每窗口一把 AI Token；不声称按店铺或 AI 单独细分权限。旧网页及接口保持兼容。

发布配置须将上架服务现有管理密钥放入中控既有受保护凭据文件的 `listing` 项，值不得出现在
部署输出中。`BACKEND_TOKEN_MANAGER_LISTING_ORIGIN` 仅接受带端口的回环 HTTP 地址；生产
复用上架中转 `127.0.0.1:18328`，没有额外监听端口。配置变更和中控新版必须同次受控验收，保留旧配置作为回滚；不创建或重置真实窗口
作为上线检查。部署后用已有管理员会话只读核对窗口及在线状态，单窗口查看与配对、任务功能在
隔离环境验证，真实业务状态不得改写。

Gate 1 已在隔离真实上架中转验证列表、单窗口查看和新建窗口；原 AI 令牌、接收凭证及排队任务
保持有效。中控桥接权限和同源测试、Token 页合成 API 及浏览器测试分别运行；这些证据不代表
Gate 2、生产配置或部署已经完成。
