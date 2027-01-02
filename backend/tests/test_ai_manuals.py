"""All identities, documents and scopes here are synthetic."""
import hashlib
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.cli.manuals import run
from app.modules.audit.models import AuditLog
from app.modules.token_management.import_manuals import Bundle
from app.modules.token_management.manual_catalog import (
    ADMIN_PATH, AI_PATH, ManualEdit, ManualSeed, visible_topics,
)
from app.modules.token_management.manual_service import SERVER_EDITOR_ID, ManualService
from app.modules.token_management.models import AiAccessKey
from app.modules.users.models import User
from tests.test_unified_access import ADMIN, ME, SUB, auth, command, environment, grant  # noqa: F401


@pytest.mark.parametrize("area,right,expected", [
    ("operations", "collection.read", {"capture", "handoff"}),
    ("operations", "candidate.source", {"source", "handoff"}),
    ("operations", "selection.run", {"selection", "handoff"}),
    ("operations", "candidate.read", {"candidates", "handoff"}),
    ("operations", "store_product.read", {"store-products"}),
    ("operations", "warehouse.read", {"warehouse", "pricing"}),
    ("operations", "marketing.read", {"marketing", "pricing"}),
    ("operations", "ledger.read", {"operations-ledger"}),
    ("operations", "ai.group_status.write", {"progress", "operations-progress"}),
    ("product", "ai.group_status.write", {"progress", "product-progress"}),
    ("product", "product.read", {"product"}),
    ("product", "listing.read", {"receipts"}),
    ("listing", "window.read", {"listing", "pricing"}),
    ("listing", "package.read", {"package"}),
    ("centre", "GET /api/v1/reporting/inspection", {"inspection"}),
    ("centre", "GET /api/v1/devices", {"devices"}),
    ("centre", "GET /api/v1/tasks", set()),
    ("operations", "collection.worker", set()),
])
def test_topics_by_permission(area, right, expected):
    assert visible_topics({area: grant(right)}, False) == expected | {"common"}
    assert visible_topics({area: grant(right, scope=[])}, True) == {"owner", "common"}


def test_no_unsafe_imports_or_implicit_scope_changes():
    article = {"title": "测试", "body": "说明", "slug": "test", "audience": "common"}
    for field, value in [("body", "   "), ("slug", "../x"), ("audience", "future"),
                         ("title", "https://docs.google.com/spreadsheets/d/example"),
                         ("body", "https://drive.google.com/file/example"),
                         ("body", "Authorization: Bearer " + "t" * 24),
                         ("body", "password=" + "x" * 20)]:
        with pytest.raises(ValidationError):
            ManualSeed(**{**article, field: value})
    with pytest.raises(ValidationError):
        Bundle(schemaVersion=2, items=[article])
    with pytest.raises(ValidationError):
        ManualEdit(body="改动", version=1, audience="common")


@pytest.mark.parametrize("extra", [
    {"body": ""}, {"body": "https://drive.google.com/file/example"}, {"version": "1"},
    {"audience": "common"}, {"title": "替换标题"}, {"actor": "administrator"},
])
def test_console_validates_before_any_write(extra):
    payload = {"id": "example", "version": 1, "body": "本地样例", **extra}
    with pytest.raises(ValidationError):
        run(None, "update", "example", BytesIO(json.dumps(payload).encode()))


@pytest.fixture
def library(environment):
    client, group = environment
    engine = create_engine(os.environ["UNIFIED_TEST_URL"], hide_parameters=True)
    prefix = "test-" + uuid4().hex + "-"
    items = [ManualSeed(slug=prefix + audience, audience=audience, title="示例" + audience, body="正文" + audience)
             for audience in ["common", "owner", "listing", "capture", "admin", "product"]]
    with Session(engine) as db:
        svc = ManualService(db)
        assert svc.import_once(items) == len(items)
        assert svc.import_once(items) == 0
    yield client, group, engine, prefix, items
    engine.dispose()


@pytest.mark.integration
def test_server_manual_edit_web_and_scoped_ai_readback(library):
    client, _, engine, prefix, _ = library
    slug = prefix + "product"
    url = ADMIN_PATH + "/" + slug
    before = client.get(url).json()
    sku_role = auth(client.post(ADMIN, json=command("模拟规格岗", {"product": grant("product.read")})))
    select_role = auth(client.post(ADMIN, json=command("模拟选品岗", {"operations": grant("collection.read")})))

    def console(action, data=None, target=slug):
        with Session(engine) as db:
            return run(db, action, target, BytesIO(json.dumps(data, ensure_ascii=False).encode()))

    source = console("read")
    assert source == {"id": slug, "version": 1, "body": before["body"]}
    draft = {**source, "body": "新增规格\n供货价与运费分开。"}
    assert console("check", draft)["changed"]
    assert console("read") == source
    assert console("update", source)["version"] == 1
    with pytest.raises(HTTPException) as mismatch:
        console("update", draft, prefix + "capture")
    assert mismatch.value.status_code == 409
    with pytest.raises(HTTPException) as missing:
        console("update", {**draft, "id": "missing-" + slug}, "missing-" + slug)
    assert missing.value.status_code == 404
    for _ in range(2):
        assert console("update", draft) == {
            "id": slug, "version": 2, "sha256": hashlib.sha256(draft["body"].encode()).hexdigest(),
        }
    latest = client.get(url).json()
    assert (latest["title"], latest["audience"]) == (before["title"], before["audience"])
    assert latest["body"] == draft["body"] and [r["version"] for r in latest["history"]] == [2, 1]
    assert client.get(AI_PATH + "/" + slug, headers=sku_role).json()["body"] == draft["body"]
    assert client.get(AI_PATH + "/" + slug, headers=select_role).status_code == 404
    assert client.put(url, headers=sku_role, json={"version": 2, "body": "改写"}).status_code == 403
    with Session(engine) as db:
        editor = db.get(User, SERVER_EDITOR_ID)
        assert not any([editor.enabled, editor.login_name, editor.password_hash, editor.is_super_account])
        audit = db.scalars(select(AuditLog).where(
            AuditLog.actor_user_id == SERVER_EDITOR_ID, AuditLog.details["manual"].astext == slug,
        )).one()
        assert audit.action == "manual.update" and audit.details == {"manual": slug, "version": 2}
    assert client.put(url, json={"version": 2, "body": "网页修改"}).status_code == 200
    with pytest.raises(HTTPException) as stale:
        console("update", draft)
    assert stale.value.status_code == 409
    assert console("read")["body"] == "网页修改"
    assert console("update", {**source, "version": 3})["version"] == 4
    assert client.get(url + "?version=2").json()["body"] == draft["body"]


@pytest.mark.integration
def test_console_standalone_uses_the_backend_db_and_does_not_echo_invalid_input(library):
    client, _, _, prefix, _ = library
    slug = prefix + "capture"

    def call(action, payload=b""):
        return subprocess.run(
            [sys.executable, "-B", "-m", "app.cli.manuals", action, slug],
            cwd=Path(__file__).resolve().parents[1], input=payload, capture_output=True, timeout=30,
        )

    article = json.loads(call("read").stdout)
    article["body"] = "服务器修改示例"
    data = json.dumps(article).encode()
    assert json.loads(call("check", data).stdout)["changed"]
    assert json.loads(call("update", data).stdout)["version"] == 2
    assert client.get(ADMIN_PATH + "/" + slug).json()["body"] == article["body"]
    invalid = call("update", json.dumps({**article, "body": "password=do-not-echo"}).encode())
    assert invalid.returncode != 0 and not invalid.stdout and b"do-not-echo" not in invalid.stderr


@pytest.mark.integration
def test_read_through_same_key_and_immediate_scope_changes(library):
    client, group, _, prefix, _ = library
    grants = {"operations": grant("collection.read"), "listing": grant("window.read", scope=["a" * 32]),
              "product": grant("product.read", scope=[group])}
    issued = client.post(ADMIN, json=command("模拟主管", grants, True))
    boss = auth(issued)
    record = issued.json()["record"]
    member = auth(client.post(SUB, headers=boss, json=command("模拟岗位", grants)))
    assert client.get(AI_PATH).status_code == 401
    assert client.get(AI_PATH, headers={"Authorization": "Bearer invalid"}).status_code == 401
    assert client.get(ADMIN_PATH, headers=boss).status_code == 403
    assert client.get(AI_PATH + "/" + prefix + "admin", headers=boss).status_code == 404
    assert client.get(AI_PATH + "/" + prefix + "owner", headers=boss).status_code == 200

    def read(headers, expected):
        reply = client.get("/api/v1/ai?includeManuals=true", headers=headers)
        assert reply.status_code == 200 and reply.headers["cache-control"] == "no-store"
        info = reply.json()
        docs = info["manuals"]
        assert docs["items"] == client.get(docs["readAll"], headers=headers).json()["items"]
        assert client.get(ME, headers=headers).json()["manuals"]["items"] == [
            {k: v for k, v in d.items() if k != "body"} for d in docs["items"]]
        assert {r["id"][len(prefix):] for r in docs["items"] if r["id"].startswith(prefix)} == expected
        assert all("history" not in d and "audience" not in d and d["body"] for d in docs["items"])
        return info["grants"]

    assert read(member, {"common", "capture", "listing", "product"}) == grants
    check = client.get(ME + "?service=listing", headers=member).json()
    assert check["scope"] == grants["listing"]["scope"] and "manuals" not in check
    assert client.get(AI_PATH + "/" + prefix + "owner", headers=member).status_code == 404
    url = ADMIN + "/" + record["id"]
    narrow = {"operations": grants["operations"]}
    change = dict(name="模拟主管", grants=narrow, revision=record["revision"], delegate=True)
    updated = client.patch(url, json=change)
    assert updated.status_code == 200 and read(member, {"common", "capture"}) == narrow
    assert client.get(AI_PATH + "/" + prefix + "listing", headers=member).status_code == 404
    revision = updated.json()["revision"]
    for action, expected in [("pause", 401), ("resume", 200), ("revoke", 401)]:
        change = client.post(url + "/" + action, params={"revision": revision})
        revision = change.json()["revision"]
        assert client.get(AI_PATH, headers=member).status_code == expected
        assert client.get(AI_PATH + "/" + prefix + "common", headers=member).status_code == expected


@pytest.mark.integration
def test_expired_key_cannot_read_saved_links(library):
    client, _, engine, prefix, _ = library
    reply = client.post(ADMIN, json=command("模拟过期", {"operations": grant("collection.read")}))
    headers = auth(reply)
    link = AI_PATH + "/" + prefix + "capture"
    assert client.get(link, headers=headers).status_code == 200
    with Session(engine) as db:
        db.get(AiAccessKey, UUID(reply.json()["record"]["id"])).expires_at = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()
    for url in (link, AI_PATH, ME + "?includeManuals=true"):
        assert client.get(url, headers=headers).status_code == 401


@pytest.mark.integration
def test_admin_save_history_replay_and_import_rollback(library):
    client, _, engine, prefix, items = library
    slug = prefix + "common"
    path = ADMIN_PATH + "/" + slug
    ai = auth(client.post(ADMIN, json=command("模拟采集", {"operations": grant("collection.read")})))
    cmd = {"body": "更新后的示例", "version": 1}
    assert client.put(path, json=cmd, headers=ai).status_code == 403
    assert client.put(path, json=cmd, headers={"Origin": "https://untrusted.invalid"}).status_code == 403
    invalid = client.put(path, json={**cmd, "extra": "must-never-echo"})
    assert invalid.status_code == 422 and "must-never-echo" not in invalid.text
    assert client.get(ADMIN_PATH).status_code == 200
    assert client.get(path + "?version=9").status_code == 404
    for _ in range(2):
        saved = client.put(path, json=cmd)
        assert saved.status_code == 200 and saved.json()["version"] == 2
        assert [h["version"] for h in saved.json()["history"]] == [2, 1]
    assert client.put(path, json={**cmd, "body": "冲突"}).status_code == 409
    assert client.get(path + "?version=1").json()["body"] == items[0].body
    with Session(engine) as db:
        svc = ManualService(db)
        assert svc.import_once(items) == 0
        extra = items[0].model_copy(update={"slug": prefix + "missing"})
        with pytest.raises(ValueError):
            svc.import_once([extra, items[0].model_copy(update={"body": "冲突"})])
        with pytest.raises(ValueError):
            svc.import_once([extra, extra])
        assert svc.repo.get(extra.slug) is None
        logs = db.scalars(select(AuditLog).where(AuditLog.action == "manual.update",
                                                 AuditLog.details["manual"].as_string() == slug)).all()
        assert len(logs) == 1 and logs[0].details == {"manual": slug, "version": 2}
    public = client.get(AI_PATH + "/" + slug + "?version=1", headers=ai).json()
    assert public["version"] == 2 and public["body"] == cmd["body"]


@pytest.mark.integration
@pytest.mark.parametrize("server_and_web", [False, True])
def test_concurrent_edit_has_one_winner(library, server_and_web):
    _, _, engine, prefix, _ = library
    slug = prefix + "common"
    barrier = Barrier(2)

    def edit(body):
        with Session(engine) as db:
            actor = db.scalar(select(User.user_id).where(User.is_super_account.is_(True)))
            if server_and_web and body == "正文二":
                actor = SERVER_EDITOR_ID
            svc = ManualService(db)
            append = svc.repo.append

            def together(*args, **kwargs):
                barrier.wait(timeout=10)
                append(*args, **kwargs)

            svc.repo.append = together
            try:
                return svc.edit(slug, ManualEdit(body=body, version=1), actor, uuid4().hex)["version"]
            except HTTPException as exc:
                return exc.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(edit, ["正文一", "正文二"])) == [2, 409]
    with Session(engine) as db:
        assert len(ManualService(db).inspect(slug)["history"]) == 2
