# 商品库自管预检 Gate 2

- 基线为 Green dev `6516d943fc0ab3b98eb87cfce51ae6e03a0ea62a`；候选 `cb28e55209cc9d3e534f164135284160c0295331` 正常 `--no-ff` 合并为 `360c5e5fbdd27f943ccfa8084f13bc0062bc47fd`。合并后的中控 Backend 和执行底座与候选一致。
- 本次无中控 Migration、无 Migration Slot；商品库也不新增表、库或 Migration。Integration 使用用户已确认的 35485 数据库隧道，仅对 `control_center_integration` 开启只读连接，版本 `20261129_0061`；未启动额外运行端口或连接生产数据库。
- Integration 只读调用旧店铺列表、新设备店铺映射和旧任务在途数接口，均为 HTTP 200 且 `Cache-Control: no-store`。授权隔离、多设备店铺映射、旧在途任务防重由 Feature 合成 PostgreSQL 回归验证。
- 合并后执行端预检、结果重放、旧链路并发和更新交接定向回归 31 项通过；Backend 预检和身份边界定向回归 8 项通过。Feature 阶段执行端全量 348 项和 Backend 默认 459 项通过；5 台设备、每台 5 店、每店 3 并发、重放与大队列均为隔离模拟。
- 商品库候选 `e84561019094e6922289074f559090999b0d9de6` 的 GitHub Product workbench CI `46291162495`（attempt 2）及 Windows CI `46291162293`（attempt 2）通过；网关 Basic 与 LAN 两种配置已在无外网容器中测试设备令牌透传。
- 本记录只证明集成验收，不代表 Green dev、正式部署、自动更新或真实店铺预检成功。兼容发布后仍须确认旧任务已完成，再打开商品库直连并在授权设备上验证；回退先停止新领取，待在途结果回传。
- Feature 工作树中有未跟踪的本次测试依赖和构建目录；自动审核阻止删除，未进入提交。保留当前候选包和回滚版本，不把临时目录当成业务代码。
