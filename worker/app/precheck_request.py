"""Build the existing fixed category requests without holding signing code."""
from __future__ import annotations

import json
from uuid import uuid4

import httpx


def build_precheck_request(values: dict, cookie: str) -> tuple[httpx.URL, bytes]:
    operation = values.get("operation", "schema")
    lids = {"schema": "029388877158", "tree": "197362053948",
            "search": "165756507732", "predict": "209821032275"}
    if operation not in lids:
        raise ValueError("unsupported category operation")
    pairs = {}
    for part in cookie.split(";"):
        key, sep, value = part.strip().partition("=")
        if sep and key in {"msToken", "s_v_web_id"}:
            pairs[key] = value
    params = {"appid": "1", "_bid": "ffa_goods", "_lid": lids[operation]}
    if pairs.get("s_v_web_id"):
        params.update({"verifyFp": pairs["s_v_web_id"], "fp": pairs["s_v_web_id"]})
    if pairs.get("msToken"):
        params["msToken"] = pairs["msToken"]
    category = values.get("category_id")
    title = values.get("title")
    if not isinstance(category, str) or not isinstance(title, str):
        raise ValueError("invalid category input")
    if operation == "schema":
        path = "/product/tproduct/getSchema"
        payload = {"context": {"feature": {"session_publish_id": "helper_" + uuid4().hex,
                                            "image_smart_publish_info": "[]"},
                               "operation_type": "select_normal,normal", "category_id": category, "ability": []},
                   "model": {"pic": {"value": []}, "title": {"value": title},
                             "goods_category_appeal": {"value": False}},
                   "appid": 1, "_bid": "ffa_goods", "_lid": lids[operation]}
    elif operation == "predict":
        image_url = values.get("image_url")
        if not isinstance(image_url, str) or not image_url:
            raise ValueError("missing image")
        path = "/product/tproduct/predictCategoryN"
        payload = {"scene": "predict_by_title_and_img", "pic": [{"url": image_url}],
                   "title": title, "publish_id": "helper_" + uuid4().hex,
                   "is_auction_or_mass": False, "appid": 1, "_bid": "ffa_goods", "_lid": "209821037550"}
    elif operation == "tree":
        if type(values.get("full_category_tree")) is not bool:
            raise ValueError("tree scope not supplied")
        path, payload = "/product/tproduct/categoryOptionsN", None
        params.update({"cid": category, "display_all": "1" if values.get("full_category_tree") else "0"})
    else:
        path, payload = "/product/tproduct/searchCategoryN", None
        params.update({"key": title, "search_type": "1"})
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8") if payload is not None else b""
    return httpx.URL("https://fxg.jinritemai.com" + path, params=params), body
