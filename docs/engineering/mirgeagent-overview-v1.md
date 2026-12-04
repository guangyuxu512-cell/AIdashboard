# MirageAgent 经营总览

独立 Vue 入口和构建位于 `frontend/overview`。复用现有人员会话、登录页、HTTP Client、控件与 Naive UI。四套主题由 `design/theme.ts` 同时生成 CSS 变量和组件主题，区域尺寸及响应式由 `design/layout.css` 统一。业务区复用同一指标盒和卡片轨道，窄屏由显示区滚动。布局偏好按浏览器和已认证账号保存在本地。

大屏使用原 Vue 3 + Naive UI 设计稿的字体比例、四色哑光 Token、四区图标和三段式中控胶囊。Inter 和 JetBrains Mono 的 Latin 字体随独立前端构建，中文使用系统字体。桌面以测得的原稿 1755×906 视口统一缩放字号、图标和控件，外层网格铺满可用窗口。分组卡参考宽高为 186×80px，支持按钮、滚轮、拖动和键盘横向滚动。超出的边缘按当前位置显示 42px 渐隐，置顶卡固定在轨道左侧。

设备胶囊显示真实设备名和最近心跳。守护状态接口暂未上报自动恢复次数，这一项显示占位符。分组卡的工作状态及流光由有效的分组 AI 汇报驱动。

右栏的 AI 岗位区预留四张卡片的面积，窄屏预留三张。岗位增多时在上方独立纵向滚动，根据位置显示顶部和底部渐隐。最新汇报头部位置由固定岗位区高度决定，汇报列表独立滚动。

前端使用 `/api/v1/reporting/overview?period=today|week|month`，按北京时间统计。运营中心按商品和业务动作去重，商品库按商品及已上报结果分别去重，上架按商品库来源、商品和店铺取本期最新结果。等待平台确认依据最新工作状态。入仓和草稿独立于在售。组内存量取完整快照，日期切换更新结果数量。售后等待接入。AI 按最新状态收件显示，工作租约有效才动画，进度需要有效的 `detail.completedCount` 与 `detail.totalCount`。

看板在前台和后台标签页都以 30 秒间隔查询汇总、设备与岗位状态。北京时间跨日时，时钟触发当前所选日期范围的额外查询，并保留已渲染的数据和分组滚动位置，收到新数据后直接更新。读取失败由下次轮询继续查询，网络恢复时立即刷新。浏览器和系统挂起期间，查询随浏览器运行恢复。

`overview` 聚合只读独立汇总库，沿用超级账号会话，浏览器无需业务 Token。其余读取复用已发布的回传、追溯、当前分组和守护接口。无数据库迁移、任务派发或平台写入。

正式站点为 `https://mirageagent.cn`。阿里云注册域名委派给 Cloudflare，根域的代理记录走与中控、商品库相同的 `siyuai` 隧道。隧道连接本机 `https://127.0.0.1:443`，源站名称和 HTTP Host 均为 `mirageagent.cn`，保持证书校验开启。独立 HTTPS vhost 按 `deploy/production/host-nginx-mirgeagent.conf` 启用。生产 Web 镜像内独立入口为 `/overview/`，哈希资源沿用既有静态回滚路径。

部署后验证源站证书及续期覆盖、前后端健康，再安装 vhost，执行 `nginx -t` 后平滑重载。公网验收检查 DNS 委派、Cloudflare 响应头、首页、静态资源和未登录的 401。配置仅反代当前登录、汇总读取和设备健康。退出新版可切回前一镜像并停用专用 vhost，原汇总持久数据继续保留。

验证覆盖 `backend/tests/test_reporting_overview.py`、`backend/tests/integration/test_postgresql_reporting_v1.py`、`pnpm --filter @control-center/frontend build:overview` 和 `playwright.overview.config.ts`。浏览器测试运行独立入口的 Real 构建和模拟业务回执。公开 HTTPS 验收及正式收件核对需在部署后执行。
