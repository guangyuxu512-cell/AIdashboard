# 商品库原有抖店预检回传 SKU 规则

继续使用已有抖店店铺授权、`getSchema`、商品预检任务和商品库直接回传。无需聚水潭上架软件、额外进程或数据库迁移。商品库仍是 SKU 匹配和预检的执行方。

2026-11-30 用 HuanYu 店铺实际读取新商品类目 `1000008509`：平台 `model.spec_detail.items` 返回颜色分类和尺码大小，前者 `support_diy=true`，后者未提供该字段；尺码树含 791 个叶选项，实际可见“均码” ID `38314`。计时器类目 `1000010090` 未返回 `items` 字段，而是明确返回 `support_diy=true` 和文本规格候选。只有这种明确可自定义且有候选的结构才将缺少 `items` 当成空数组；显式 `null` 及未知格式保留未确认。这是抖店返回，不是聚水潭规则。样例和测试仅覆盖已观察结构，不代表全部类目。

Gate 1：候选基于 Green `9b3819f3ff5da3f7b0c65c13f29df7b44983d471`，仅修改已存在的 `douyin.category_schema` 能力、其测试及本文。无 Migration Slot、PostgreSQL 修改或额外运行进程。`python -m pytest tests/test_douyin_precheck_capability.py tests/test_direct_precheck_delivery.py` 定向 56 项通过；完整测试在任务隔离依赖目录补齐项目已声明的 `pystray` 后通过。仍需独立 Gate 2、CI、正式签名能力更新和一台已授权设备真实回传核验，不能由本条代替发布记录。

仅商品库直传任务在成功结果中增加可选 `sku_rules`。按白名单保留类目级规则、规格类型和完整选项树；不回传 `spec_detail.value`、`origin_value`、商品 SKU、图片、Session 或其他未识别字段。规则缺失、结构未知或超过大小限制时该字段为 `null`，既有属性结果仍成功。`central` 结果信封保持不变；商品库先部署兼容接收器后才能发布能力包，回滚时先回退能力包，再回退商品库接收器。保留原设备、店铺和会话，不新增数据库或端口。

独立审查发现初版遗漏 `product_direct` 商品库自有派发模式，已补回 `product`、`product_direct` 两种直传，以及真实能力包执行、商品库领取与结果回传的链路回归；`central` 的原结构仍不变。修订后的提交需重新进行 Gate 2 和 CI，不能沿用初版的审查结论。

本文件仅记录功能契约与开发证据；生产发布状态、各设备实际能力版本和真实预检以完成发布后的记录为准。
