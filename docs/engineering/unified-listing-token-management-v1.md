# 上架 AI 令牌统一管理

本方案处于隔离验证阶段，尚未部署。统一 Token 页面通过中控超级账号会话管理
上架 AI 令牌；浏览器只访问同源 `/api/v1/token-management/listing/` 受限桥接，
中控从受保护的凭据文件读取上架管理密钥并通过回环访问中转，不把密钥发送到页面。

中转负责保存加密的 AI 令牌、权限和窗口范围。每个 AI 令牌可以授权指定的多个窗口，
或明确选择全部窗口（包括将来新接入的窗口）；有权限的管理员可以再次查看令牌。
原来的单窗口 AI 令牌、接收端凭据、窗口绑定和任务不变，旧接口继续有效。
旧单窗口令牌也可在统一页面查看，标记为旧令牌，不在新页面改写或重置它。

| 操作 | 桥接路径（相对 `/api/v1/token-management/listing/`） |
| --- | --- |
| 窗口列表 | `GET listing/admin/windows` |
| 令牌和权限 | `GET listing/admin/ai-tokens`、`GET listing/admin/ai-tokens/permissions` |
| 创建令牌 | `POST listing/admin/ai-tokens` |
| 查看令牌 | `POST listing/admin/ai-tokens/{id}/reveal` |
| 查看旧令牌 | `GET listing/admin/legacy-ai-tokens`、`POST listing/admin/legacy-ai-tokens/{id}/reveal` |
| 修改或撤销 | `PATCH` 或 `DELETE listing/admin/ai-tokens/{id}` |

人员超级账号才可管理，写操作需要同源检查，响应不缓存。独立上架中转的数据库
新增访问令牌和设备注册记录；发布时先备份中转数据库，并验证旧任务和令牌兼容。
自动注册通过本机已授权的现有窗口建立设备凭据，再自动接入同一安装下的新窗口；
全新电脑如果没有可信窗口，仍需由受控部署流程初始化设备授权，不能承诺仅安装即可接入。
窗口注册不等于回执范围已授权：当前回执授权仍按窗口与商品库、店铺单独配置。
新令牌显示窗口是否已有任何回执范围；当目标店铺在该窗口所有已配置商品库中均
未获授权时拒绝接收任务。这一检查尚不能确认普通任务执行时实际连接的是哪个商品库。
自动配置新窗口回执范围、核实实际商品库并在切换时阻止误投递仍待实现及联调，
完成前不得将该功能作为多窗口完整自动化上线。

生产发布前须将现有上架管理密钥安全地加入中控已有受保护凭据文件的 `listing` 项，
保留其他项目并验证权限；`BACKEND_TOKEN_MANAGER_LISTING_ORIGIN` 只接受带端口的
回环 HTTP 地址。按中控 Gate 1、Gate 2 和各服务 CI、备份、发布及回滚流程分别执行；
隔离测试或 CI 通过不代表已上线。
