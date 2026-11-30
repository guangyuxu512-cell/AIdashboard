# 店铺商品直连回传 Gate 1

- 基线：Green dev `43cd3594ab0e294618d86dbdc6b1de6329a05451`。真实设备验收时，运营中心直连队列已收到 RPA 回执，但店铺商品技能因只接受旧的 `operations` 通道返回 `OPERATIONS_DELIVERY_REQUIRED`。
- 范围：店铺商品技能同时接受旧通道和新 `operations_direct` 通道；其他回传通道继续拒绝。输入、结果结构、登录资料和商品库预检不变。需发布更新后的独立签名技能包，并确认设备实际加载；仅更新底座不够。
- 验证：`python -m pytest -q tests/test_merchant_products_capability.py tests/test_operations_owned_execution.py tests/test_douyin_precheck_capability.py` 通过。覆盖四种商品状态、两种通道、完整商品资料的脱敏、原通道拒绝和商品库预检回归。
- 数据库及 Migration Slot：无；测试不连接生产数据库。回滚需发布序列更高的旧技能内容，不降低签名清单序列。真实店铺、技能包更新及完整商品同步仍须在发布后验收。
