# 按设备管理上架与看门狗

开发基线为 dev 2945ecd8。迁移位 20261220_0066 从 20261207_0065 串行接续，Feature 库 control_center_feat_watchdog_reporting，唯一写入目标为新的 device_software 表。保留原守护快照、任务与设备结构，原版本不读取新增表。

## 功能与权限

中控设备管理和经营汇总的中控明细共用“管理软件”。只有真人超级管理员可读取和修改分配，设备范围沿用 DeviceService。GET、PUT /api/v1/devices/{device_id}/software 以 revision 做比较更新，保存后回读；显示设备确认时要求设置版本相同、观察在两分钟内。只保存当前设置、修改人、修改时间及最新状态。界面上的发布版本来自发布目录，运行版本来自实际进程。

新旧设备均默认沿用本机监控，升级看门狗本身不会额外安装应用。管理聚水潭上架后，开关分别控制自动更新和异常重启。取消管理只停此项的守护和更新；不结束进程、不卸载、不写用户配置。看门狗自身的自动更新另设开关。1688 和工作站继续使用原协议。

原心跳成功后以 X-Device-Software: 1 协商。新版守护独立线程以既有 HTTPS 设备凭据请求 GET /api/v1/worker/software 并 PUT 同一路径回报，下载仅走同源 GET /api/v1/worker/software/{product}/{sha256}。无命令、任意安装路径、外部重定向或上传包入口。上报只含心跳序号、设置版本、软件版本和枚举状态。不改变原心跳请求体、进程状态或业务回执。设备切换、迟到回报或旧版服务器不能发起新的切换。

## 发布顺序

1. 使用全局 release-gates/v1/gate.py 对每个软件、通道、设备做独立 pre / run / post。CI 必须对应正式提交；数据库备份先真恢复，先部署兼容的后端、迁移和两套 Web，再启用新守护。向下兼容时保留表，生产不降库。旧守护不支持在线自我接管，首次需按原维护流程安装到固定目录，登录项、计划任务、桌面快捷方式均只指向该目录。
2. 两款包复用已经线下签发的 release.json、release.sig 和 publisher.pub.xml。第一次安装守护后用该版 siyu-watchdog.exe --bind-guard-release <上述三文件所在目录> 核完整目录和版本并登记。原有上架的可信版本必须先用原 --bind-listing-diagnostic 方式核对并绑定。软件数据不放进安装树。未确认的旧任务不能用切换版本来清锁。
3. 现有 worker_capability_package_dir 的 managed/{listing-tool 或 siyu-watchdog}/ 下放三份签名材料及 packages/<sha256>.zip。仅通过经门禁绑定的发布脚本原子写入 targets/<设备UUID>.json。文件字段 device 为当前设备 UUID 字符串、revision 为回读的设置版号、sha256 为已核验签名包摘要、until 为不超过 15 分钟的 Unix 截止秒。一次只开一台，过期、摘要或版本改变须重新走门禁。不在浏览器提供发包授权，勾选管理不等于发布授权。空闲窗口超出授权期限时等待下一次已审批发布。取消授权先撤该目标文件。服务端只读分发目录，不部署私钥。
4. 已有上架沿用原绝对路径。新装落在 D:/思余软件/聚水潭上架。核签名、字节数、程序及全树后才允许替换。进程实际存活、匹配活动文件、未处理记录、反馈和任务须逐项验证；旧版不支持请求退出时等待用户正常退出。新版进程在执行任何任务前回写一次性启动标识，收到确认才创建工作区。标记不明不强杀，授权撤回后不继续切换。
5. 守护自身从独立的已验签候选目录启动切换助手。只能更换本机已登记的同一守护。检查新旧安装树、让 daemon 和 sentinel 自行退出，固定入口接管并核对两个角色的进程和状态。不会终止普通业务软件。任一监测项异常先停下核实。
6. 运维独立回读新版本、进程、启动项、监控、连续心跳与业务数据，执行 post。程序显示的状态不替代 post 或冷启动验收。失败时按原发布流程单独回滚；上架在启动确认前可自动回退，确认后可能已有真实业务，只允许先核实。保留状态与业务文件，绝不借回滚重放任务。中控可将设置改回沿用本机。
7. 清理在 post 通过后单独执行。按实际运行路径核对同级 .previous、.rejected、.incoming、.update-listing-tool、.update-siyu-watchdog；只有已退役、无引用、无混入数据且有云端回滚包时清理。未处理的遗留安装树会阻止下一个版本覆盖。严禁删除用户数据、绑定、历史结果或活动文件。

## 验证入口

- backend 以独立 PostgreSQL 运行 pytest -m integration tests/integration/test_managed_software.py tests/integration/test_watchdog_status_postgres.py。
- Windows 使用 worker 测试依赖、watchdog 与 worker 的模块路径，运行 pytest watchdog/tests。用 scripts/build-watchdog.ps1 的 OutputRoot 指定本次独立 D 盘输出。
- frontend 的 vue-tsc、vitest 设备管理组件和两套 Vite 生产构建。上架独立仓库运行 watchdog-update、watchdog-activity 与 close-workspaces 回归。
