# MirageAgent 账号卡片设置同步：第二轮 Gate 2

- 候选 `8333a538038e729d577fe691d75650a8196678a1`，基线 Green dev `7059011af394707da1e06e7422bedc836c14dfd5`；精确候选 CI [47609859208](https://github.com/guangyuxu512-cell/AIdashboard/actions/runs/47609859208) 四项通过。
- 首轮合入后发现 `mirageagent.cn` 的独立 Nginx 白名单会将新增接口返回 404，已撤回首轮集成；本轮重新覆盖实际公网入口，不能把首轮记录当作本轮完整验收。
- 后端和前端与首轮已审 `741fc6e793222715f80cada723c375ca9145fa0c` 内容完全一致。已在 `control_center_integration` 验证 0064、真实 PostgreSQL 并发创建与更新的版本互斥，SQLite 人员身份接口回归通过。首次 0064 升级前的 root-only 备份与原始数据保持记录见旧 Gate 2；未降级删除配置。
- 独立工作树复验两个浏览器的旧配置迁移、新电脑读取、失败与冲突提示；Feature 精确代码的大屏生产构建、类型检查、ESLint 与 20 项浏览器回归通过。浏览器均为隔离合成身份，不冒称真实双物理电脑验收。
- 使用实际候选 vhost 和线上同款 Nginx 的隔离容器验证精确路径 GET/PUT、拒绝其他方法和相邻路径，既有汇总路由保持；入口脚本的首次安装、幂等失败、校验/重载失败恢复与旧配置漂移拒绝均在独立模拟目录通过。正式 vhost 未因测试修改。
- 发布仍须等待本合并的精确 dev CI 与 Release Gate、正式 main CI、备份和公网实际验收；数据库回退保留 0064 及账号配置。
