import asyncio
from copy import deepcopy
from datetime import UTC, datetime, timedelta
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
import httpx

from app.contracts import ExecutionStatus, WorkerTask
from app.rpa_session_bridge import RpaBridgeError


path = Path(__file__).resolve().parents[1] / "capabilities" / "douyin_category_schema" / "capability.py"
spec = importlib.util.spec_from_file_location("douyin_capability_for_test", path)
capability = importlib.util.module_from_spec(spec)
spec.loader.exec_module(capability)


class Host:
    device_id = uuid4()
    platform_calls = 0

    def __init__(self, code):
        self.code = code

    async def read_session(self, local_shop_id, platform_shop_id):
        return SimpleNamespace(user_agent="synthetic-agent")

    def cookie_header(self, session):
        return "session=synthetic-cookie"

    async def sign_precheck(self, task_id, cookie, user_agent):
        return {"url": "synthetic", "body": "synthetic"}

    async def post_schema(self, signed, cookie, user_agent, params):
        self.platform_calls += 1
        return 200, {"code": self.code, "data": {"model": {"category_properties": {"items": [
            {"id": "size", "label": "规格", "rules": [{"type": "max_input_num", "value": 3}],
             "ignored": "must-not-persist", "options": [{"id": 1, "name": "小"}]}
        ]}}}}


def task():
    return WorkerTask(task_id=uuid4(), skill_id="douyin.category_schema",
        input={"category_id": "1000005146", "title": "demo", "local_shop_id": "a", "platform_shop_id": "123"},
        lease_until=datetime.now(UTC) + timedelta(seconds=60))


@pytest.mark.parametrize("platform_code", [0, "0"])
def test_success_normalizes_numeric_code_and_keeps_only_safe_fields(platform_code):
    host = Host(platform_code)
    result = asyncio.run(capability.execute(host, task()))
    assert result.status is ExecutionStatus.SUCCESS
    assert result.result["platform_code"] == 0
    assert result.result["items"][0]["rules"] == [{"type": "max_input_num", "value": 3}]
    assert "ignored" not in result.result["items"][0]
    assert "synthetic-cookie" not in repr(result)
    assert host.platform_calls == 1


@pytest.mark.parametrize("delivery", ["product", "product_direct"])
def test_product_precheck_returns_real_douyin_sku_metadata_without_product_values(delivery):
    # Structure and IDs observed from HuanYu getSchema for category 1000008509;
    # the sample intentionally contains only two of the platform's 791 sizes.
    class SkuHost(Host):
        async def post_schema(self, signed, cookie, user_agent, params):
            return 200, {"code": 0, "data": {"model": {
                "category_properties": {"items": [{"id": "1687", "label": "品牌"}]},
                "spec_detail": {"required": True, "available": True, "hidden": False,
                    "value": [{"name": "synthetic-private-product-value"}],
                    "additions": {"disable_add": True, "spec_limit": 3, "spec_single_limit": 200,
                                  "origin_value": [{"name": "synthetic-private-product-value"}]},
                    "items": [
                        {"id": "private-product-axis", "required": True, "available": True, "hidden": False,
                         "additions": {"cp_id": 2752, "name": "颜色分类", "support_diy": True,
                                       "ui_type": "cascader_multi_select", "property_values": [
                                           {"cp_id": 4471, "cpv_id": 7054, "value": "白色系", "is_leaf": False,
                                            "children": [{"cp_id": 2752, "cpv_id": 35497,
                                                          "value": "白色", "is_leaf": True}]}]}},
                        {"id": "private-product-axis2", "required": True, "available": True, "hidden": False, "disabled": False,
                         "additions": {"cp_id": 4704, "name": "尺码大小", "ui_type": "cascader_multi_select",
                                       "property_values": [{"cp_id": 4705, "cpv_id": 231118,
                                           "value": "中国码", "is_leaf": False, "children": [
                                               {"cp_id": 4704, "cpv_id": 12924, "value": "M", "is_leaf": True},
                                               {"cp_id": 4704, "cpv_id": 38314, "value": "均码", "is_leaf": True}]}]}}
                    ]}}}}

    product_task = task().model_copy(update={"result_delivery": delivery,
                                            "direct_attempt": 1 if delivery == "product_direct" else None})
    result = asyncio.run(capability.execute(SkuHost(0), product_task))
    assert result.status is ExecutionStatus.SUCCESS
    sku = result.result["sku_rules"]
    assert sku["additions"]["spec_limit"] == 3
    assert sku["items"][0]["additions"]["support_diy"] is True
    assert "support_diy" not in sku["items"][1]["additions"]
    assert sku["items"][1]["disabled"] is False
    assert sku["items"][1]["additions"]["property_values"][0]["children"][1]["cpv_id"] == 38314
    assert "private-product" not in repr(result) and "synthetic-cookie" not in repr(result)
    # Existing central consumers keep their original outer envelope exactly.
    old = asyncio.run(capability.execute(SkuHost(0), task()))
    assert "sku_rules" not in old.result


def test_missing_or_malformed_sku_rules_do_not_break_attribute_precheck():
    class InvalidSkuHost(Host):
        async def post_schema(self, signed, cookie, user_agent, params):
            return 200, {"code": 0, "data": {"model": {
                "category_properties": {"items": [{"id": "1687", "label": "品牌"}]},
                "spec_detail": {"items": [{"additions": {"name": "尺码", "property_values": "invalid"}}],
                                "additions": {}}}}}

    result = asyncio.run(capability.execute(InvalidSkuHost(0), task().model_copy(update={"result_delivery": "product"})))
    assert result.status is ExecutionStatus.SUCCESS
    assert result.result["items"][0]["label"] == "品牌"
    assert result.result["sku_rules"] is None


def _sku_measure_spec():
    # Structure observed for category 1000004722; unit IDs and product values
    # below are synthetic and are not copied from a shop or product.
    return {"required": True, "available": True, "hidden": False, "disabled": False,
        "additions": {"support_diy": True}, "items": [
            {"required": False, "available": True, "hidden": False,
             "additions": {"cp_id": 1, "name": "颜色分类", "support_diy": True,
                           "ui_type": "multi_select", "property_values": [
                               {"cp_id": 1, "cpv_id": 1, "value": "示例颜色", "is_leaf": True}]}},
            {"required": True, "available": True, "hidden": False, "disabled": False,
             "additions": {"cp_id": 2, "name": "件数", "support_diy": True, "ui_type": "measure",
                 "measure_templates": [{"template_id": 609, "display_name": "件数", "value_modules": [{
                     "module_id": 1318, "input_type": "input", "prefix": "", "suffix": "",
                     "prefix_id": 0, "suffix_id": 0, "extra": {"unit_rule_type": "不区分单位"},
                     "value_required": True, "unit_linkage": None, "value_options": [],
                     "value": "synthetic-private-product-value",
                     "unit_options": [{"label": name, "value": number} for number, name in
                                      enumerate(("个", "只", "片", "瓶", "对"), start=1)],
                     "validate_rule": {"data_type": "", "time_format": "", "min": 1, "max": 1000,
                                       "precision": 0, "unit_rules": []}}]}]}}]}


@pytest.mark.parametrize("delivery", ["product", "product_direct"])
def test_product_sku_measure_template_preserves_observed_metadata_only(delivery):
    class MeasureHost(Host):
        async def post_schema(self, signed, cookie, user_agent, params):
            return 200, {"code": 0, "data": {"model": {
                "category_properties": {"items": [{"id": "1687", "label": "品牌"}]},
                "spec_detail": _sku_measure_spec()}}}

    request = task().model_copy(update={"input": {**task().input, "category_id": "1000004722"},
                                        "result_delivery": delivery,
                                        "direct_attempt": 1 if delivery == "product_direct" else None})
    result = asyncio.run(capability.execute(MeasureHost(0), request))
    assert result.status is ExecutionStatus.SUCCESS
    color, measure = result.result["sku_rules"]["items"]
    assert color["additions"]["ui_type"] == "multi_select"
    assert color["additions"]["property_values"][0]["value"] == "示例颜色"
    addition = measure["additions"]
    assert addition["has_measure_templates"] is True
    template = addition["measure_templates"][0]
    assert template["template_id"] == 609
    module = template["value_modules"][0]
    assert module["module_id"] == 1318 and module["input_type"] == "input"
    assert module["prefix_id"] == module["suffix_id"] == 0
    assert module["extra"] == {"unit_rule_type": "不区分单位"}
    assert [unit["label"] for unit in module["unit_options"]] == ["个", "只", "片", "瓶", "对"]
    assert module["validate_rule"] == {"data_type": "", "time_format": "", "min": 1, "max": 1000,
                                       "precision": 0, "unit_rules": []}
    assert "synthetic-private-product-value" not in repr(result) and "synthetic-cookie" not in repr(result)
    central = asyncio.run(capability.execute(MeasureHost(0), task()))
    assert "sku_rules" not in central.result


@pytest.mark.parametrize("fault", [
    "no_template_id", "empty_name", "no_modules", "two_modules", "bad_module_id", "other_input",
    "required_missing", "linkage_missing", "linkage_unknown", "option_values", "units_missing",
    "unit_null", "unit_missing_id", "unit_missing_label", "unit_duplicate_id", "unit_duplicate_label",
    "unit_hidden", "unit_disabled", "unit_unavailable", "rule_missing", "data_type_null",
    "min_missing", "max_null", "min_bool", "max_nan", "reversed_bounds", "precision_missing",
    "precision_bool", "precision_negative", "unit_rules_missing", "unit_rules_complex", "unsafe_hint", "unsafe_unit",
    "other_ui", "prefix_id_missing", "prefix_id_bool", "prefix_id_nonzero", "suffix_id_missing", "suffix_id_nonzero",
    "extra_missing", "extra_null", "extra_unknown", "extra_other", "time_format_missing", "time_format_other",
])
def test_sku_measure_unknown_shapes_keep_marker_without_dropping_other_rules(fault):
    spec = deepcopy(_sku_measure_spec())
    template = spec["items"][1]["additions"]["measure_templates"][0]
    module = template["value_modules"][0]
    rule, units = module["validate_rule"], module["unit_options"]
    if fault == "no_template_id": template.pop("template_id")
    elif fault == "empty_name": template["display_name"] = ""
    elif fault == "no_modules": template["value_modules"] = []
    elif fault == "two_modules": template["value_modules"].append(deepcopy(module))
    elif fault == "bad_module_id": module["module_id"] = True
    elif fault == "other_input": module["input_type"] = "enum_diy"
    elif fault == "required_missing": module.pop("value_required")
    elif fault == "linkage_missing": module.pop("unit_linkage")
    elif fault == "linkage_unknown": module["unit_linkage"] = {"unrecognized": True}
    elif fault == "option_values": module["value_options"] = [{"label": "other"}]
    elif fault == "units_missing": module.pop("unit_options")
    elif fault == "unit_null": units[0] = None
    elif fault == "unit_missing_id": units[0].pop("value")
    elif fault == "unit_missing_label": units[0].pop("label")
    elif fault == "unit_duplicate_id": units[1]["value"] = units[0]["value"]
    elif fault == "unit_duplicate_label": units[1]["label"] = units[0]["label"]
    elif fault == "unit_hidden": units[0]["hidden"] = True
    elif fault == "unit_disabled": units[0]["disabled"] = True
    elif fault == "unit_unavailable": units[0]["available"] = False
    elif fault == "rule_missing": module.pop("validate_rule")
    elif fault == "data_type_null": rule["data_type"] = None
    elif fault == "min_missing": rule.pop("min")
    elif fault == "max_null": rule["max"] = None
    elif fault == "min_bool": rule["min"] = True
    elif fault == "max_nan": rule["max"] = float("nan")
    elif fault == "reversed_bounds": rule["min"] = 1001
    elif fault == "precision_missing": rule.pop("precision")
    elif fault == "precision_bool": rule["precision"] = False
    elif fault == "precision_negative": rule["precision"] = -1
    elif fault == "unit_rules_missing": rule.pop("unit_rules")
    elif fault == "unit_rules_complex": rule["unit_rules"] = [{"unit_id": 1, "min": 1, "max": 10}]
    elif fault == "unsafe_hint": module["required_tips"] = "cookie=synthetic-secret"
    elif fault == "unsafe_unit": units[0]["label"] = "Bearer synthetic-secret"
    elif fault == "other_ui": spec["items"][1]["additions"]["ui_type"] = "multi_value_measure"
    elif fault == "prefix_id_missing": module.pop("prefix_id")
    elif fault == "prefix_id_bool": module["prefix_id"] = False
    elif fault == "prefix_id_nonzero": module["prefix_id"] = 7
    elif fault == "suffix_id_missing": module.pop("suffix_id")
    elif fault == "suffix_id_nonzero": module["suffix_id"] = 7
    elif fault == "extra_missing": module.pop("extra")
    elif fault == "extra_null": module["extra"] = None
    elif fault == "extra_unknown": module["extra"] = {"unit_rule_type": "不区分单位", "unknown_rule": True}
    elif fault == "extra_other": module["extra"] = {"unit_rule_type": "分单位"}
    elif fault == "time_format_missing": rule.pop("time_format")
    elif fault == "time_format_other": rule["time_format"] = "HH:mm"
    rules = capability._sku_rules({"spec_detail": spec})
    assert rules is not None
    assert rules["items"][0]["additions"]["ui_type"] == "multi_select"
    addition = rules["items"][1]["additions"]
    assert addition["has_measure_templates"] is True and "measure_templates" not in addition
    assert "synthetic-private-product-value" not in repr(rules) and "synthetic-secret" not in repr(rules)


@pytest.mark.parametrize("layer", ["template", "module", "validate_rule", "unit"])
@pytest.mark.parametrize("field,value", [
    ("future_constraint", {"max": 0}),
    ("hidden", True), ("disabled", True), ("available", False),
    ("hidden", None), ("disabled", 0), ("available", "true"),
])
def test_sku_measure_unrecognized_fields_and_states_remain_unknown(layer, field, value):
    spec = deepcopy(_sku_measure_spec())
    template = spec["items"][1]["additions"]["measure_templates"][0]
    module = template["value_modules"][0]
    target = {"template": template, "module": module, "validate_rule": module["validate_rule"],
              "unit": module["unit_options"][0]}[layer]
    target[field] = value
    original = deepcopy(spec)

    rules = capability._sku_rules({"spec_detail": spec})

    assert spec == original
    assert rules["items"][0]["additions"]["ui_type"] == "multi_select"
    addition = rules["items"][1]["additions"]
    assert addition["has_measure_templates"] is True
    assert "measure_templates" not in addition
    assert "synthetic-private-product-value" not in repr(rules)


@pytest.mark.parametrize("layer", ["template", "module", "validate_rule", "unit"])
def test_sku_measure_explicit_neutral_states_keep_known_template(layer):
    spec = _sku_measure_spec()
    template = spec["items"][1]["additions"]["measure_templates"][0]
    module = template["value_modules"][0]
    target = {"template": template, "module": module, "validate_rule": module["validate_rule"],
              "unit": module["unit_options"][0]}[layer]
    target.update({"disabled": False, "hidden": False, "available": True})

    addition = capability._sku_rules({"spec_detail": spec})["items"][1]["additions"]

    assert addition["has_measure_templates"] is True
    assert "measure_templates" in addition
    assert "synthetic-private-product-value" not in repr(addition)


@pytest.mark.parametrize("delivery", ["product", "product_direct"])
def test_unknown_sku_measure_constraint_stays_unknown_through_delivery(delivery):
    class UnknownMeasureHost(Host):
        async def post_schema(self, signed, cookie, user_agent, params):
            sku = _sku_measure_spec()
            sku["items"][1]["additions"]["measure_templates"][0]["future_constraint"] = {"max": 0}
            return 200, {"code": 0, "data": {"model": {
                "category_properties": {"items": [{"id": "1687", "label": "品牌"}]},
                "spec_detail": sku}}}

    request = task().model_copy(update={"result_delivery": delivery,
                                        "direct_attempt": 1 if delivery == "product_direct" else None})
    result = asyncio.run(capability.execute(UnknownMeasureHost(0), request))

    assert result.status is ExecutionStatus.SUCCESS
    addition = result.result["sku_rules"]["items"][1]["additions"]
    assert addition["has_measure_templates"] is True and "measure_templates" not in addition
    assert "synthetic-private-product-value" not in repr(result) and "synthetic-cookie" not in repr(result)


@pytest.mark.parametrize("layer", ["spec_detail", "spec_additions", "item", "item_additions"])
def test_unknown_outer_sku_constraint_does_not_expose_measure_template(layer):
    spec = _sku_measure_spec()
    field = spec["items"][1]
    target = {"spec_detail": spec, "spec_additions": spec["additions"],
              "item": field, "item_additions": field["additions"]}[layer]
    target["future_constraint"] = {"min": 999}
    original = deepcopy(spec)

    rules = capability._sku_rules({"spec_detail": spec})

    assert spec == original
    assert rules["items"][0]["additions"]["ui_type"] == "multi_select"
    addition = rules["items"][1]["additions"]
    assert addition["has_measure_templates"] is True and "measure_templates" not in addition
    assert "synthetic-private-product-value" not in repr(rules)


@pytest.mark.parametrize("layer", ["spec_detail", "item"])
@pytest.mark.parametrize("field,value", [("available", None), ("hidden", None), ("disabled", None)])
def test_unknown_outer_sku_state_does_not_expose_measure_template(layer, field, value):
    spec = _sku_measure_spec()
    target = spec if layer == "spec_detail" else spec["items"][1]
    target[field] = value

    addition = capability._sku_rules({"spec_detail": spec})["items"][1]["additions"]

    assert addition["has_measure_templates"] is True and "measure_templates" not in addition


def test_known_outer_product_values_are_discarded_without_hiding_measure_rules():
    spec = _sku_measure_spec()
    spec["value"] = [{"name": "synthetic-private-product-value"}]
    spec["additions"]["origin_value"] = [{"name": "synthetic-private-product-value"}]
    spec["items"][1]["id"] = "synthetic-private-product-id"
    spec["items"][1]["value"] = "synthetic-private-product-value"

    rules = capability._sku_rules({"spec_detail": spec})

    assert "measure_templates" in rules["items"][1]["additions"]
    assert "synthetic-private-product-value" not in repr(rules)
    assert "synthetic-private-product-id" not in repr(rules)


def test_observed_outer_field_names_with_unresolved_semantics_remain_unknown():
    # These field names were reported from platform responses; values here are
    # synthetic. In particular, an action can depend on other form fields.
    spec = _sku_measure_spec()
    spec.update({"actions": [{"type": "refetch"}], "id": "synthetic-id", "label": "规格",
                 "required_tips": ""})
    spec["additions"].update({"all_spec_pic_required": False, "audit_reason_detail": None,
                              "enable_preview": True, "enable_template": True, "expand_spec_pic": False,
                              "has_split": False, "spec_remark_len_limit": 18, "support_sort_spec": True})
    field = spec["items"][1]
    field.update({"id": "synthetic-item", "label": "件数", "required_tips": ""})
    field["additions"]["is_recommend"] = True

    rules = capability._sku_rules({"spec_detail": spec})

    addition = rules["items"][1]["additions"]
    assert addition["has_measure_templates"] is True and "measure_templates" not in addition
    assert "synthetic-private-product-value" not in repr(rules)


def test_real_generic_type_shape_omits_items_but_exposes_custom_candidates():
    # getSchema category 1000010090 genuinely omitted items; this is an
    # excerpt of category metadata, not a copy of a product or its SKUs.
    model = {"spec_detail": {"required": True, "available": True, "hidden": False,
        "additions": {"support_diy": True, "spec_limit": 3, "spec_candidate_rules": [
            {"id": "20000", "required": False, "available": True, "hidden": False,
             "additions": {"name": "颜色", "support_diy": True, "ui_type": "text", "is_default": False}},
            {"id": "30000", "required": False, "available": True, "hidden": False,
             "additions": {"name": "款式", "support_diy": True, "ui_type": "text", "is_default": False}}]}}}
    result = capability._sku_rules(model)
    assert result["items"] == []
    assert [row["additions"]["name"] for row in result["additions"]["spec_candidate_rules"]] == ["颜色", "款式"]
    model["spec_detail"]["items"] = None
    assert capability._sku_rules(model) is None


def _free_form_spec():
    # Sanitized platform shape seen for 1000010088 and 1000009509.
    # Do not include product values or Session data in the fixture.
    return {"required": True, "available": True, "hidden": False, "disabled": False, "value": [],
            "additions": {"support_diy": True, "spec_limit": 3, "spec_single_limit": 200,
                          "spec_value_limit": 450, "spec_item_len_limit": 64, "spec_value_len_limit": 64}}


@pytest.mark.parametrize("category", ["1000010088", "1000009509"])
@pytest.mark.parametrize("delivery", ["product", "product_direct"])
def test_explicit_free_form_categories_return_rules_through_product_delivery(category, delivery):
    class FreeFormHost(Host):
        async def post_schema(self, signed, cookie, user_agent, params):
            return 200, {"code": 0, "data": {"model": {
                "category_properties": {"items": [{"id": "1687", "label": "品牌"}]},
                "spec_detail": _free_form_spec()}}}

    request = task().model_copy(update={"input": {**task().input, "category_id": category},
                                        "result_delivery": delivery,
                                        "direct_attempt": 1 if delivery == "product_direct" else None})
    result = asyncio.run(capability.execute(FreeFormHost(0), request))
    assert result.status is ExecutionStatus.SUCCESS
    assert result.result["category_id"] == category
    rules = result.result["sku_rules"]
    assert rules["items"] == []
    assert rules["additions"] == _free_form_spec()["additions"]
    assert "value" not in rules and "synthetic-cookie" not in repr(result)


@pytest.mark.parametrize("field,value", [
    ("required", None), ("required", "true"),
    ("available", False), ("available", None), ("available", "true"),
    ("hidden", True), ("hidden", None), ("hidden", "false"),
    ("disabled", True), ("disabled", None), ("disabled", "false"),
    ("value", None), ("value", ""), ("value", [{"name": "private-product-value"}]),
])
def test_free_form_unknown_or_disabled_platform_state_is_not_inferred(field, value):
    spec = _free_form_spec()
    spec[field] = value
    assert capability._sku_rules({"spec_detail": spec}) is None


@pytest.mark.parametrize("field", ["required", "available", "hidden", "disabled", "value"])
def test_free_form_missing_platform_state_is_not_inferred(field):
    spec = _free_form_spec()
    spec.pop(field)
    assert capability._sku_rules({"spec_detail": spec}) is None


@pytest.mark.parametrize("field", ["spec_limit", "spec_single_limit", "spec_value_limit",
                                   "spec_item_len_limit", "spec_value_len_limit"])
@pytest.mark.parametrize("value", [None, False, 0, -1, "3"])
def test_free_form_unknown_or_invalid_limits_are_not_inferred(field, value):
    spec = _free_form_spec()
    spec["additions"][field] = value
    assert capability._sku_rules({"spec_detail": spec}) is None


@pytest.mark.parametrize("field", ["spec_limit", "spec_single_limit", "spec_value_limit",
                                   "spec_item_len_limit", "spec_value_len_limit"])
def test_free_form_missing_limits_are_not_inferred(field):
    spec = _free_form_spec()
    spec["additions"].pop(field)
    assert capability._sku_rules({"spec_detail": spec}) is None


@pytest.mark.parametrize("override", [
    {"support_diy": False}, {"support_diy": None}, {"support_diy": "true"},
    {"disable_add": True}, {"disable_add": None}, {"disable_add": "false"},
    {"spec_candidate_rules": None}, {"spec_candidate_rules": "unknown"},
])
def test_free_form_unknown_or_prohibited_options_stay_unknown(override):
    spec = _free_form_spec()
    spec["additions"].update(override)
    assert capability._sku_rules({"spec_detail": spec}) is None


def test_free_form_explicitly_null_items_do_not_become_empty():
    spec = _free_form_spec()
    spec["items"] = None
    assert capability._sku_rules({"spec_detail": spec}) is None


def test_sku_options_are_not_truncated_when_category_has_hundreds():
    options = [{"cp_id": 4704, "cpv_id": index + 1, "value": str(index), "is_leaf": True}
               for index in range(1001)]
    projected = capability._sku_rules({"spec_detail": {"additions": {}, "items": [
        {"required": True, "additions": {"cp_id": 4704, "name": "尺码大小",
            "ui_type": "cascader_multi_select", "property_values": options}}]}})
    assert len(projected["items"][0]["additions"]["property_values"]) == 1001


@pytest.mark.parametrize("delivery", ["product", "product_direct"])
def test_sku_rules_never_make_the_complete_wire_envelope_too_large(monkeypatch, delivery):
    monkeypatch.setattr(capability, "MAX_RESULT", 4096)
    monkeypatch.setattr(capability, "MAX_ITEMS", 4096)
    host, request = Host(0), task().model_copy(update={"result_delivery": delivery,
        "direct_attempt": 1 if delivery == "product_direct" else None})
    rule = {"additions": {}, "items": [{"required": True, "additions": {
        "cp_id": 4704, "name": "尺码大小", "ui_type": "cascader_multi_select", "property_values": [
            {"cp_id": 4704, "cpv_id": 38314, "value": "均码", "is_leaf": True}]}}]}
    identity = {"kind": capability.SKILL_ID, "category_id": request.input["category_id"],
                "device_id": str(host.device_id), "local_shop_id": request.input["local_shop_id"],
                "platform_shop_id": request.input["platform_shop_id"]}
    result = {**identity, "http_status": 200, "platform_code": 0,
              "items": [{"id": "field", "label": ""}], "sku_rules": rule}
    encoded = lambda value: json.dumps(value, ensure_ascii=False, sort_keys=True,
                                        separators=(",", ":"), allow_nan=False).encode("utf-8")
    result["items"][0]["label"] = "x" * (capability.MAX_RESULT - 10 - len(encoded(result)))
    assert len(encoded(result)) <= capability.MAX_RESULT
    assert len(encoded({"status": "success", "result": result, "error_code": None,
                        "error_message": None})) > capability.MAX_RESULT

    class LargeHost(Host):
        device_id = host.device_id
        async def post_schema(self, signed, cookie, user_agent, params):
            return 200, {"code": 0, "data": {"model": {
                "category_properties": {"items": result["items"]}, "spec_detail": rule}}}

    actual = asyncio.run(capability.execute(LargeHost(0), request))
    assert actual.status is ExecutionStatus.SUCCESS and actual.result["sku_rules"] is None
    assert len(encoded({"status": "success", "result": actual.result, "error_code": None,
                        "error_message": None})) <= capability.MAX_RESULT


def test_schema_field_hints_survive_without_product_values_or_unknown_shapes():
    class HintHost(Host):
        async def post_schema(self, signed, cookie, user_agent, params):
            return 200, {"code": 0, "data": {"model": {"category_properties": {"items": [
                {"id": "one", "label": "数量", "placeholder": "请选择数量", "value": "synthetic-secret"},
                {"id": "two", "label": "属性", "placeholder": {"cookie": "synthetic-secret"}},
                {"id": "three", "label": "属性", "placeholder": "x" * 501},
            ]}}}}

    result = asyncio.run(capability.execute(HintHost(0), task()))
    assert result.status is ExecutionStatus.SUCCESS
    items = result.result["items"]
    assert items[0]["placeholder"] == "请选择数量"
    assert "placeholder" not in items[1] and "placeholder" not in items[2]
    assert "synthetic-secret" not in repr(result)


def test_schema_preserves_observed_per_unit_limits_without_inventing_a_missing_unit():
    rules = [{"unit_id": 6, "min": 1, "max": 1825},
             {"unit_id": 7, "min": 0.033, "max": 60.833},
             {"unit_id": 10, "min": 0.003, "max": 5.069}]

    class UnitRuleHost(Host):
        async def post_schema(self, signed, cookie, user_agent, params):
            return 200, {"code": 0, "data": {"model": {"category_properties": {"items": [{
                "id": "2988", "required": False,
                "additions": {"ui_type": "measure", "measure_templates": [{"template_id": 182,
                    "value_modules": [{"module_id": 432, "input_type": "input", "value_required": True,
                        "unit_linkage": None, "extra": {"unit_rule_type": "分单位"},
                        "unit_options": [{"label": "天", "value": 6}, {"label": "月", "value": 7},
                                         {"label": "年", "value": 10}, {"label": "个月", "value": 242}],
                        "validate_rule": {"data_type": "float", "precision": 3,
                                          "min": None, "max": None, "unit_rules": rules}}]}]},
                "value": "synthetic-sensitive-product-value"}]}}}}

    result = asyncio.run(capability.execute(UnitRuleHost(0), task()))
    assert result.status is ExecutionStatus.SUCCESS
    field = result.result["items"][0]
    module = field["additions"]["measure_templates"][0]["value_modules"][0]
    assert field["required"] is False and module["value_required"] is True
    assert module["unit_linkage"] is None and "extra" not in module
    assert module["validate_rule"]["unit_rules"] == rules
    assert {unit["value"] for unit in module["unit_options"]} == {6, 7, 10, 242}
    assert 242 not in {rule["unit_id"] for rule in module["validate_rule"]["unit_rules"]}
    assert "synthetic-sensitive-product-value" not in repr(result)


@pytest.mark.parametrize(("raw", "expected"), [
    (None, None), ([], []), ([{"present": True}], [{"present": True}]),
    ([{"unit_id": 6, "min": None, "max": None}], [{"unit_id": 6, "min": None, "max": None}]),
    ([{"unit_id": 6, "min": 1, "max": 2, "cookie": "synthetic-secret"}], [{"present": True}]),
    ([{"unit_id": 6, "min": 1, "max": 2},
      {"unit_id": 7, "min": 1, "max": 2, "future_rule": True}], [{"present": True}]),
    ([{"unit_id": 6, "min": 1}], [{"present": True}]),
    ([{"unit_id": 6, "min": 1, "max": 2}, {"unit_id": 6, "min": 1, "max": 2}], [{"present": True}]),
    ([{"unit_id": 6, "min": 3, "max": 2}], [{"present": True}]),
    ([{"unit_id": True, "min": 1, "max": 2}], [{"present": True}]),
    ([{"unit_id": 6, "min": False, "max": 2}], [{"present": True}]),
    ([{"unit_id": 6, "min": float("nan"), "max": 2}], [{"present": True}]),
    ([{"unit_id": 6, "min": 1, "max": {"secret": "synthetic-secret"}}], [{"present": True}]),
    ({"unit_id": 6, "min": 1, "max": 2}, [{"present": True}]),
])
def test_unknown_unit_rule_shapes_remain_unknown_without_leaking(raw, expected):
    projected = capability._project({"unit_rules": raw}, "validation")
    assert projected["unit_rules"] == expected
    assert "synthetic-secret" not in repr(projected)


def test_unknown_unit_linkage_remains_a_presence_marker():
    projected = capability._project({"unit_linkage": {"cookie": "synthetic-secret"}}, "module")
    assert projected == {"unit_linkage": {"present": True}}


def test_material_template_options_and_matching_picture_rule_are_sanitized():
    # Metadata shape observed in the platform's 1000010274 page schema. The
    # returned picture values and unrelated fields are deliberately excluded.
    class PictureHost(Host):
        async def post_schema(self, signed, cookie, user_agent, params):
            return 200, {"code": 0, "data": {"model": {
                "category_properties": {"items": [{"id": "785", "label": "面料材质",
                    "additions": {"ui_type": "multi_value_measure", "diy_type": 1,
                        "measure_templates": [{"template_id": 873, "value_modules": [{
                            "module_id": 1854, "input_type": "enum_diy", "value_options": [
                                {"label": "棉", "value": "棉", "private": "synthetic-secret"},
                                {"label": "木棉", "value": "木棉"},
                            ]}]}]}}]},
                "category_property_pic": {"available": True, "items": [{
                    "id": "785", "label": "水洗标/吊牌图", "label_tips": "上传图片可智能识别并预填材质信息",
                    "required": False, "hidden": False, "available": True,
                    "value": {"urls": ["synthetic-secret"]}, "events": {"secret": "synthetic-secret"}}]}}}}

    result = asyncio.run(capability.execute(PictureHost(0), task()))
    assert result.status is ExecutionStatus.SUCCESS
    field = result.result["items"][0]
    options = field["additions"]["measure_templates"][0]["value_modules"][0]["value_options"]
    assert options == [{"label": "棉", "value": "棉"}, {"label": "木棉", "value": "木棉"}]
    assert field["property_picture"] == {"id": "785", "label": "水洗标/吊牌图", "required": False,
                                         "label_tips": "上传图片可智能识别并预填材质信息"}
    assert "synthetic-secret" not in repr(result)


def test_picture_rule_requires_an_unambiguous_visible_platform_field():
    items = [{"id": "785"}, {"id": "other"}]
    field = {"id": "785", "label": "水洗标", "required": False}
    capability._picture_rules({"category_property_pic": {"items": [field]}}, items)
    assert "property_picture" in items[0] and "property_picture" not in items[1]
    for group in (
        {"hidden": True, "items": [field]},
        {"items": [{**field, "hidden": True}]},
        {"items": [{"id": "785", "label": "水洗标"}]},
        {"items": [field, field]},
    ):
        result = [{"id": "785"}]
        capability._picture_rules({"category_property_pic": group}, result)
        assert "property_picture" not in result[0]


@pytest.mark.parametrize(("platform_code", "expected"), [(True, None), ("00", "00"), ("E_600.2-A", "E_600.2-A")])
def test_business_rejection_preserves_safe_code(platform_code, expected):
    result = asyncio.run(capability.execute(Host(platform_code), task()))
    assert result.status is ExecutionStatus.FAILED
    assert result.result["platform_code"] == expected
    assert result.result["error_stage"] == "platform"


@pytest.mark.parametrize(("message", "expected"), [
    ("登录状态已过期，请重新登录", "SHOP_SESSION_EXPIRED"),
    ("请先登录", "SHOP_SESSION_EXPIRED"),
    ("无权访问此接口", "PLATFORM_BUSINESS_REJECTED"),
    ("本次请求存在安全风险", "PLATFORM_BUSINESS_REJECTED"),
    ("网络异常，请稍后重试", "PLATFORM_BUSINESS_REJECTED"),
])
def test_only_explicit_login_failures_invalidate_a_session(message, expected):
    class RejectedHost(Host):
        async def post_schema(self, signed, cookie, user_agent, params):
            return 200, {"code": 10004, "msg": message}

    result = asyncio.run(capability.execute(RejectedHost(10004), task()))
    assert result.status is ExecutionStatus.FAILED
    assert result.error_code == expected


@pytest.mark.parametrize("http_status", [403, 500, 503])
def test_http_or_network_failure_alone_does_not_invalidate_session(http_status):
    class NetworkHost(Host):
        async def post_schema(self, signed, cookie, user_agent, params):
            raise TimeoutError()

    class ForbiddenHost(Host):
        async def post_schema(self, signed, cookie, user_agent, params):
            return http_status, {"code": 10004, "msg": "请先登录"}

    assert asyncio.run(capability.execute(NetworkHost(0), task())).error_code == "PLATFORM_REQUEST_FAILED"
    assert asyncio.run(capability.execute(ForbiddenHost(0), task())).error_code == "PLATFORM_BUSINESS_REJECTED"


def test_unauthorized_with_explicit_login_message_invalidates_session():
    class UnauthorizedHost(Host):
        async def post_schema(self, signed, cookie, user_agent, params):
            return 401, {"code": 10004, "msg": "请先登录"}

    assert asyncio.run(capability.execute(UnauthorizedHost(0), task())).error_code == "SHOP_SESSION_EXPIRED"


def test_queued_known_expired_snapshot_never_calls_platform():
    class NoRequestHost(Host):
        async def read_session(self, local_shop_id, platform_shop_id):
            raise AssertionError("known-expired session must not be read")

    queued = task()
    queued.input["skip_expired_session"] = True
    host = NoRequestHost(0)
    result = asyncio.run(capability.execute(host, queued))
    assert result.error_code == "SHOP_SESSION_EXPIRED"
    assert host.platform_calls == 0


def test_session_bridge_timeout_is_reported_without_signing_or_platform_request():
    class TimedOutHost(Host):
        async def read_session(self, local_shop_id, platform_shop_id):
            raise RpaBridgeError("RPA_BRIDGE_SESSION_TIMEOUT")

        async def sign_precheck(self, *args):
            raise AssertionError("signer must not be called")

    host = TimedOutHost(0)
    result = asyncio.run(capability.execute(host, task()))
    assert result.status is ExecutionStatus.FAILED
    assert result.result["error_stage"] == "session"
    assert result.result["safe_error_code"] == "RPA_BRIDGE_SESSION_TIMEOUT"
    assert host.platform_calls == 0


@pytest.mark.parametrize(("operation", "path", "data"), [
    ("tree", "/product/tproduct/categoryOptionsN", [{"id": 1, "name": "家居", "is_leaf": False,
                                                       "parent_cid": 0, "ignored": "synthetic-secret"}]),
    ("search", "/product/tproduct/searchCategoryN", [{"id": 2, "name": "床品", "ignored": "synthetic-secret"}]),
    ("predict", "/product/tproduct/predictCategoryN", {"predict_cid": 3, "candidate_category_details": [
        {"first_cid": 3, "first_cname": "服饰", "deleted": False, "forbidden_status": 0,
         "ignored": "synthetic-secret"}]}),
])
def test_category_lookup_uses_local_session_and_projects_result(operation, path, data):
    params = {"category_id": "0", "title": "商品", "local_shop_id": "a", "platform_shop_id": "123",
              "operation": operation}
    if operation == "predict":
        params["image_url"] = "https://image.test/a.jpg"
    calls = []

    class LookupHost(Host):
        def __init__(self):
            self._transport = httpx.MockTransport(lambda request: (calls.append(request), httpx.Response(200, json={
                "code": 0, "data": data}))[1])

        async def read_session(self, local_shop_id, platform_shop_id):
            from pydantic import SecretStr
            return SimpleNamespace(user_agent="synthetic-agent", cookies=[
                SimpleNamespace(name="session", value=SecretStr("synthetic-cookie"),
                                domain=".jinritemai.com", path="/")])

        async def sign_precheck(self, task_id, cookie, user_agent):
            query = {"appid": "1", "_bid": "ffa_goods", "_lid": "1", "a_bogus": "synthetic-signature"}
            if operation == "tree":
                query.update({"cid": "0", "display_all": "0"})
            if operation == "search":
                query.update({"key": "商品", "search_type": "1"})
            body = (json.dumps({"title": "商品", "pic": [{"url": params["image_url"]}],
                                "scene": "predict_by_title_and_img"}) if operation == "predict" else "")
            return {"url": str(httpx.URL("https://fxg.jinritemai.com" + path, params=query)), "body": body}

    lookup_task = task()
    lookup_task.input = params
    result = asyncio.run(capability.execute(LookupHost(), lookup_task))
    assert result.status is ExecutionStatus.SUCCESS
    assert result.result["operation"] == operation and len(calls) == 1
    assert "synthetic-secret" not in json.dumps(result.result)
    assert "synthetic-cookie" not in repr(result)


def test_category_lookup_rejects_a_wrong_target_without_request():
    host = Host(0)
    host._transport = httpx.MockTransport(lambda request: pytest.fail("unexpected request"))
    signed = {"url": "https://untrusted.invalid/product/tproduct/predictCategoryN?a_bogus=x", "body": "{}"}
    with pytest.raises(RuntimeError, match="PRECHECK_TRANSPORT_FAILED"):
        asyncio.run(capability._post_lookup(host, signed, "synthetic-cookie", "agent", {"operation": "predict"}))


@pytest.mark.parametrize("display_all", ["0", "1"])
def test_category_tree_accepts_both_signed_scopes_without_losing_platform_status(display_all):
    calls = []
    host = Host(0)
    host._transport = httpx.MockTransport(lambda request: (calls.append(request), httpx.Response(200, json={
        "code": 0, "data": [{"id": "1000011128", "name": "热水袋", "is_leaf": True,
                              "parent_cid": "1000005081", "enable": 1, "industry_status": 2,
                              "secret": "synthetic-secret"}]}))[1])
    signed = {"url": "https://fxg.jinritemai.com/product/tproduct/categoryOptionsN?"
                     f"cid=1000005081&display_all={display_all}&a_bogus=synthetic", "body": ""}
    status, payload = asyncio.run(capability._post_lookup(
        host, signed, "synthetic-cookie", "agent", {"operation": "tree", "category_id": "1000005081"}))
    assert status == 200 and len(calls) == 1
    assert capability._lookup_data("tree", payload["data"]) == [{
        "id": "1000011128", "name": "热水袋", "is_leaf": True, "parent_cid": "1000005081",
        "enable": 1, "industry_status": 2}]


@pytest.mark.parametrize("query", ["display_all=2", "display_all=0&display_all=1", "display_all=1&cid=99"])
def test_category_tree_rejects_invalid_scope_or_duplicate_query(query):
    host = Host(0)
    host._transport = httpx.MockTransport(lambda request: pytest.fail("unexpected request"))
    signed = {"url": "https://fxg.jinritemai.com/product/tproduct/categoryOptionsN?"
                     f"cid=1000005081&{query}&a_bogus=synthetic", "body": ""}
    with pytest.raises(RuntimeError, match="PRECHECK_TRANSPORT_FAILED"):
        asyncio.run(capability._post_lookup(host, signed, "synthetic-cookie", "agent",
                                           {"operation": "tree", "category_id": "1000005081"}))


def test_search_keeps_only_explicit_category_ids_and_never_returns_raw_fields():
    raw = {"list": [{"category_list": [{"id": 10, "name": "餐具"}, {"id": 11, "name": "汤勺"}],
                      "secret": "synthetic-secret"}, {"category_id": 11, "name": "汤勺"}, {"name": "无 ID"}]}
    assert capability._search_candidates(raw) == [{"id": "11", "name": "餐具 > 汤勺", "path": "餐具 > 汤勺"}]
    assert capability._search_candidates({"list": [{"categoryLeafId": 11, "third_cname": "汤勺",
        "first_cname": "餐饮厨具", "second_cname": "餐具"}]}) == [
            {"id": "11", "name": "汤勺", "path": "餐饮厨具 > 餐具 > 汤勺"}]
