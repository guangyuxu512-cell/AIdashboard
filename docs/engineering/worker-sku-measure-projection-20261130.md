# Worker SKU 数值和单位模板投影候选

## 范围与兼容顺序

- Green dev 基线 `0f2a019f8013b71b9ba955556cf097df4925cb2b`；当前生产能力 `2.0.5`。本候选只在既有商品库 `product`、`product_direct` 结果中扩展 SKU 规则，不改变中控 `central` 结果、Worker 底座、店铺 Session 或商品。
- **不得先发布此 Worker 能力**：旧商品库的 `read_douyin_sku_rules` 会拒绝新增嵌套字段，并使整份 SKU 规则不可用。商品库兼容接收器须先通过其流程并上线；然后本候选再经独立 Gate 2、Green dev、Release Gate 和签名能力发布。
- 商品库工作区中的兼容草稿与本候选做过合成联测，但草稿既不是正式商品库版本，也不代表真实商品已完成验证。
- **当前 Gate 2 退回，真实类目仍未解决**：两店真实 `1000004722` 响应的规格外层包含 `refetch` 动作，依赖预售、黄金价格类型及品牌属性（`category_properties.1687[0].value_name`）；商品库直连和原中控请求均未提供这些商品实际状态，已有证据不能证明可忽略。本草稿对无法证明含义的外层字段保守保留未确认，不得以合成样例通过代替真实字段可用性，不得签名发布。

## 投影契约

对于已观察到的 `ui_type=measure`，保留 `items[].additions.has_measure_templates=true`，并在明确、受支持时新增 `items[].additions.measure_templates`。仅白名单返回以下平台定义，不返回商品填写值或 Session：

```json
{
  "has_measure_templates": true,
  "measure_templates": [{
    "template_id": 609,
    "display_name": "件数",
    "value_modules": [{
      "module_id": 1318,
      "input_type": "input",
      "prefix": "",
      "prefix_id": 0,
      "suffix": "",
      "suffix_id": 0,
      "extra": {"unit_rule_type": "不区分单位"},
      "value_required": true,
      "unit_linkage": null,
      "value_options": [],
      "unit_options": [{"label": "个", "value": 23}],
      "validate_rule": {
        "data_type": "",
        "time_format": "",
        "min": 1,
        "max": 1000,
        "precision": 0,
        "unit_rules": []
      }
    }]
  }]
}
```

该示例仅为类目规则的脱敏摘录。可保留已有白名单内的模板提示字段；单位列表以平台实际返回为准，例子不声称全部单位。`data_type` 原样传递，空字符串不会改写为数值类型。

当前只投影单个模板、单个 `input` 模块、明确的数值边界／精度和不区分单位约束。规格、规格级 additions、对应字段及字段 additions、模板、模块、校验规则和单位中的未知字段，以及未知或不启用的隐藏／禁用／可用状态，均不透传完整模板。已知的商品输入值只丢弃、不下发。未知控件、缺项、非空未知联动、单位单独约束、异常范围、重复单位、非零前后缀 ID、不明 `extra` 和非空时间格式同样保留 `has_measure_templates=true` 作为未知标记。商品库必须对完整模板独立校验，不能将标记或缺失字段当作允许。

## 验证和待办

- Worker 定向测试：`python -m pytest tests/test_douyin_precheck_capability.py -q`，207 项通过，覆盖两个商品库传输、原 central 信封、已发布自由规格、模板内外未知约束和状态边界。真实外层字段的含义与可用性仍未解决。
- 首次与当时尚未提交的商品库兼容草稿做内存联测：示例数值和单位可识别，超界、非整数和未知单位保持未知；旧商品库解析器会拒绝新字段，验证了先兼容再发布的必要性。这次历史联测不是正式跨项目 Gate。
- 商品库侧后续交接称兼容版本 `ae94467` 已上线，GitHub main 为 `31dc28196f7d06cf5872880c5fd4be1d0e31f84f`；部署事实仍须在独立 Gate 2 核对。使用该 main 的解析器和合成商品在内存中联测：脱敏规则摘录可识别，模板内外 8 层新增未知约束保持未确认，未读取或修改生产数据。该摘录没有完整的真实外层字段，不能当作真实类目通过。
- 无 Migration、数据库、端口或 Electron；无真实商品更新。待商品库兼容版本上线后重新核对其精确版本和双向契约，并完成 Worker Gate 2、CI、签名发布、设备实际加载和真实类目只读复验。
- 回滚已发布能力须发布更高序号的旧版签名清单，保留旧能力包和设备数据，不能回退为较低序号的清单。
