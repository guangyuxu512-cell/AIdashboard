"""Manual visibility is derived from effective business grants, never a second grant."""
import re

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

AI_PATH = "/api/v1/ai/manuals"
ADMIN_PATH = "/api/v1/token-management/manuals"
DISCOVERY = {"index": AI_PATH, "readAll": AI_PATH + "?full=true",
             "hint": "按目录 path 读取最新手册，或用 GET /api/v1/ai?includeManuals=true 一次取回权限和正文。沿用本岗授权。"}

# A topic describes documentation only. Business calls still check each operation and scope.
TOPICS = {
    "common": ("所有已授权 AI", "", ()),
    "owner": ("大总管", "", ()),
    "pricing": ("上架、营销或仓库查询", "", ()),
    "handoff": ("选品、采集或找货源", "", ()),
    "progress": ("分组进度上报", "", ()),
    "operations-progress": ("运营中心进度上报", "operations", ("ai.group_status.write",)),
    "product-progress": ("商品库进度上报", "product", ("ai.group_status.write",)),
    "admin": ("仅管理员", "", ()),
    "selection": ("罗盘选品", "operations", ("selection.read", "selection.run", "selection.schedule.trigger",
                                             "strategy.read", "strategy.write", "strategy.schedule")),
    "candidates": ("候选商品", "operations", ("candidate.read", "candidate.write", "candidate.move", "candidate.delete")),
    "capture": ("抖音采集", "operations", ("collection.submit", "collection.read")),
    "source": ("智能店长找货源", "operations", ("candidate.source",)),
    "operations-ledger": ("运营任务账本", "operations", ("ledger.read", "ledger.report", "ledger.candidate", "ledger.types")),
    "marketing": ("优惠营销", "operations", ("marketing.read", "marketing.write", "marketing.reconcile")),
    "store-products": ("店铺商品同步与分组", "operations", ("store_product.read", "store_product.sync", "store_product.group")),
    "warehouse": ("仓库上下架", "operations", ("warehouse.read", "warehouse.write", "warehouse.reconcile")),
    "product": ("商品库", "product", ("product.read", "product.update", "product.create", "product.export",
                                   "precheck.read", "precheck.run", "image.upload", "group.assign", "category.read",
                                   "product.delete", "group.read", "group.create", "group.update", "group.delete",
                                   "precheck.group_rules", "category.rules_write")),
    "receipts": ("逐店回执", "product", ("listing.read", "listing.plan", "listing.manage")),
    "listing": ("上架工具", "listing", ("window.read", "task.read", "task.create")),
    "package": ("上架资料包", "listing", ("package.read", "package.write")),
    "inspection": ("AI 巡检", "centre", ("GET /api/v1/reporting/inspection",)),
    "devices": ("设备查询", "centre", ("GET /api/v1/devices", "GET /api/v1/devices/watchdog-overview",
                                    "GET /api/v1/devices/local-shop-overview")),
}


def visible_topics(grants, delegate):
    topics = {"common"}
    if delegate:
        topics.add("owner")

    def has(area, *rights):
        grant = grants.get(area)
        return grant and grant["scope"] != [] and set(rights).intersection(grant["permissions"])

    topics.update(name for name, (_, area, rights) in TOPICS.items() if area and has(area, *rights))
    if topics.intersection({"operations-progress", "product-progress"}):
        topics.add("progress")
    if "listing" in topics or has("operations", "marketing.read", "warehouse.read"):
        topics.add("pricing")
    if topics.intersection({"selection", "capture", "source", "candidates"}):
        topics.add("handoff")
    return topics


# Never turn a private Drive link into a required runtime dependency.
_UNSAFE = re.compile(
    r"(?:drive|docs)\.google\.com/|(?:^|[^\w])syai_[a-z0-9_-]{43}\b|"
    r"\bbearer\s+[a-z0-9_.-]{12,}|-----BEGIN [^-]*PRIVATE KEY-----|"
    r"(?:password|cookie|api[_-]?key|access[_-]?token|authorization|密钥|密码|令牌)"
    r"""["']?\s*[:=：]\s*["']?(?!bearer\b)[\w.+/=-]{8,}|https?://[^\s/]+:[^\s/]+@""", re.I
)


class ManualText(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    body: str = Field(min_length=1)

    @field_validator("body")
    @classmethod
    def valid_body(cls, text):
        if "\x00" in text or _UNSAFE.search(text):
            raise ValueError("请去掉凭据和外部云盘链接")
        return text


class ManualEdit(ManualText):
    version: int = Field(strict=True, ge=1)


class ManualSeed(ManualText):
    slug: str = Field(max_length=64, pattern=r"^[a-z][a-z0-9-]*$")
    title: str = Field(min_length=1, max_length=128)
    audience: str

    @model_validator(mode="after")
    def known_topic(self):
        if self.audience not in TOPICS or _UNSAFE.search(self.title) or "\x00" in self.title:
            raise ValueError("手册名称或阅读范围无效")
        return self
