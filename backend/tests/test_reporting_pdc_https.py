"""Exercise the pinned ProductDataCenter outbox over real loopback HTTPS."""
import importlib.util
import ipaddress
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import types
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from sqlalchemy import create_engine, make_url, select, text
from sqlalchemy.orm import Session

from app.main import create_app
from app.modules.api_tokens.models import ApiToken
from app.modules.api_tokens.service import ApiTokenService
from app.modules.reporting.models import ReportingEvent, ReportingSourceToken
from app.modules.users.models import User


pytestmark = pytest.mark.integration
def _pinned_pdc():
    repository = os.environ.get("PDC_REPORTING_WORKTREE")
    if not repository:
        pytest.skip("PDC_REPORTING_WORKTREE is needed for the pinned two-project test")
    commit = os.environ.get("PDC_REPORTING_COMMIT", "")
    assert re.fullmatch(r"[0-9a-f]{40}", commit), "a full verified PDC commit is required"
    package = types.ModuleType("isolated_pdc_reporting")
    package.__path__ = []
    sys.modules[package.__name__] = package
    loaded = []
    names = ("store", "reporting", "group_snapshot") if os.environ.get("PDC_TEST_DATABASE_URL") else ("store", "reporting")
    for name in names:
        path = f"backend/app/modules/ai_workflow/{name}.py"
        code = subprocess.run(["git", "-C", repository, "show", f"{commit}:{path}"],
                              capture_output=True, check=True).stdout.decode("utf-8")
        module_name = f"{package.__name__}.{name}"
        module = types.ModuleType(module_name)
        module.__package__ = package.__name__
        sys.modules[module_name] = module
        exec(compile(code, path, "exec"), module.__dict__)
        loaded.append(module)
    return loaded


def _test_certificate(directory: Path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "isolated-loopback")])
    now = datetime.now(UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
            .sign(key, hashes.SHA256()))
    cert_file, key_file = directory / "loopback-cert.pem", directory / "loopback-key.pem"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))
    return cert_file, key_file


def test_pdc_outbox_real_https_and_lost_ack(tmp_path):
    if not os.environ.get("BACKEND_DATABASE_URL") or not os.environ.get("BACKEND_REPORTING_DATABASE_URL"):
        pytest.skip("dedicated central and reporting PostgreSQL URLs are required")
    central = make_url(os.environ["BACKEND_DATABASE_URL"])
    reporting = make_url(os.environ["BACKEND_REPORTING_DATABASE_URL"])
    assert central.host == reporting.host == "127.0.0.1" and central.port == reporting.port == 55499
    assert central.database == "control_center_feat_ai_reporting_auth_20261202"
    assert reporting.database == "control_center_feat_ai_reporting_20261202" or re.fullmatch(
        r"control_center_feat_ai_reporting_https_20261202(?:_[0-9]+)?", reporting.database or "")
    modules = _pinned_pdc()
    store_module, sender_module = modules[:2]
    central_engine, reporting_engine = create_engine(central), create_engine(reporting)
    raw_token, token_id = "ccai_" + secrets.token_urlsafe(40), uuid4()
    with Session(central_engine) as session:
        assert session.scalar(text("select current_database()")) == central.database
        user = session.scalar(select(User).where(User.is_super_account.is_(True)))
        if user is None:
            user = User(display_name="isolated admin", enabled=True, is_super_account=True)
            session.add(user)
            session.flush()
        session.add(ApiToken(token_id=token_id, owner_user_id=user.user_id, name="isolated pdc sender",
            token_hash=ApiTokenService._hash(raw_token), permissions=["POST /api/v1/reporting/events",
                "GET /api/v1/reporting/group-collections/watermark",
                "GET /api/v1/reporting/group-collections/snapshots/{sequence}", "GET /api/v1/reporting/groups"],
            team_ids=None, enabled=True))
        session.commit()
    with Session(reporting_engine) as session:
        assert session.scalar(text("select current_database()")) == reporting.database
        session.add(ReportingSourceToken(source="product-library", token_id=token_id))
        session.commit()

    token_path = tmp_path / "sender-token"
    token_path.write_text(raw_token, encoding="utf-8")
    cert_file, key_file = _test_certificate(tmp_path)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    config = uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="error",
                            ssl_certfile=str(cert_file), ssl_keyfile=str(key_file))
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    try:
        store = store_module.WorkflowStore(tmp_path / "workflow.sqlite3", reporting_enabled=True)
        product = {"product_id": "pdc-https-" + uuid4().hex, "source_product_id": "3856577486943027576",
                   "group_id": str(uuid4()), "group_name": "隔离商品组"}
        state, attempt = {"leaseUntil": "2026-12-02T04:30:00+00:00"}, str(uuid4())
        work = sender_module.work_event(state, product, attempt, "working")
        result = sender_module.result_event(state, product, attempt, "completed", routing=True)
        moved = sender_module.routing_event(sender_module.move_context(product, attempt, work["taskId"]),
                                             str(uuid4()), "completed")
        with store.transaction() as db:
            for value in (moved, result, work):
                store.enqueue_locked(db, value)
        settings = types.SimpleNamespace(reporting_base_url=f"https://127.0.0.1:{port}", reporting_token_file=token_path)
        client = sender_module.ReportingClient(settings, transport=httpx.HTTPTransport(verify=str(cert_file)))
        outbox = sender_module.ReportingOutbox(store)
        first = outbox.reserve(100)
        accepted, error = client.send(first)
        assert accepted is None and error == "receiver_unavailable"
        assert outbox.finish(first, error=error, current=100)
        listener.listen(128)
        thread.start()
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)
        assert server.started
        first_retry = outbox.reserve(103)
        assert first_retry["eventId"] == first["eventId"]
        accepted, error = client.send(first_retry)
        assert accepted is not None and error is None
        # The receiver committed but the sender lost the reply before acknowledging.
        assert outbox.finish(first_retry, error="receiver_unavailable", current=103)
        assert outbox.reserve(104)["eventId"] != first["eventId"]
        retry = outbox.reserve(108)
        assert retry["eventId"] == first["eventId"]
        accepted, error = client.send(retry)
        assert accepted is not None and error is None
        assert outbox.finish(retry, accepted_at=accepted, current=108)
        # Release the independently leased second entry by expiry, then deliver the rest.
        for clock in (135, 136):
            entry = outbox.reserve(clock)
            assert entry is not None
            accepted, error = client.send(entry)
            assert accepted is not None and error is None
            assert outbox.finish(entry, accepted_at=accepted, current=clock)
        assert outbox.reserve(200) is None
        with Session(reporting_engine) as session:
            rows = session.scalars(select(ReportingEvent).where(ReportingEvent.source == "product-library",
                ReportingEvent.subject_id == product["product_id"])).all()
            assert {row.event_type for row in rows} == {"work.status", "item.result", "item.routing"}
            assert len(rows) == 3
        if len(modules) == 3:
            snapshot_module = modules[2]
            pdc_url = make_url(os.environ["PDC_TEST_DATABASE_URL"])
            assert pdc_url.host == "127.0.0.1" and pdc_url.port == 55499
            assert re.fullmatch(r"control_center_feat_ai_reporting_pdc_20261202(?:_[0-9]+)?", pdc_url.database or "")
            pdc_engine = create_engine(pdc_url)
            group_ids = [str(uuid4()) for _ in range(101)]
            with pdc_engine.begin() as connection:
                assert connection.scalar(text("select current_database()")) == pdc_url.database
                connection.execute(text("CREATE TABLE IF NOT EXISTS product_groups (group_id uuid PRIMARY KEY, group_name text NOT NULL)"))
                connection.execute(text("CREATE TABLE IF NOT EXISTS products (product_id text PRIMARY KEY, group_id uuid)"))
                connection.execute(text("INSERT INTO product_groups(group_id,group_name) VALUES (:group_id,:name)"),
                    [{"group_id": group_id, "name": f"测试分组-{index}"} for index, group_id in enumerate(group_ids)])
                connection.execute(text("INSERT INTO products(product_id,group_id) VALUES (:product_id,:group_id)"),
                    [{"product_id": str(uuid4()), "group_id": group_id} for group_id in group_ids for _ in range(3)])
            reconciler = snapshot_module.SnapshotReconciler(pdc_engine, store, client)
            watermark = reconciler.reconcile()
            capture = snapshot_module.GroupSnapshot(pdc_engine, store).capture(remote_watermark=watermark, interval=0, current=200)
            assert capture["groupCount"] == 101 and capture["partCount"] == 3
            with store.transaction() as db:
                db.execute("UPDATE workflow_reporting_outbox SET available_at=500 WHERE event_id IN "
                           "(SELECT event_id FROM workflow_reporting_snapshot_parts WHERE snapshot_sequence=? AND part_index=0)",
                           (capture["snapshotSequence"],))
            for clock in (201, 202):
                entry = outbox.reserve(clock, allow_snapshots=True)
                assert entry is not None and entry["snapshot"]
                accepted, error = client.send(entry)
                assert accepted is not None and error is None
                assert outbox.finish(entry, accepted_at=accepted, current=clock)
            water = client.lookup("/api/v1/reporting/group-collections/watermark")
            assert water["maxSnapshotSequence"] == capture["snapshotSequence"]
            assert water["currentSnapshotSequence"] is None
            last = outbox.reserve(501, allow_snapshots=True)
            assert last is not None and last["snapshot"]
            accepted, error = client.send(last)
            assert accepted is not None and error is None
            assert outbox.finish(last, error="receiver_unavailable", current=501)
            retry = outbox.reserve(504, allow_snapshots=True)
            assert retry["eventId"] == last["eventId"]
            accepted, error = client.send(retry)
            assert accepted is not None and error is None
            assert outbox.finish(retry, accepted_at=accepted, current=504)
            detail = client.lookup(f"/api/v1/reporting/group-collections/snapshots/{capture['snapshotSequence']}")
            assert detail["completed"] and detail["groupCount"] == 101 and len(detail["receivedParts"]) == 3
            assert reconciler.reconcile() == capture["snapshotSequence"]
            groups = []
            for page in (1, 2):
                response = client.client.get(f"https://127.0.0.1:{port}/api/v1/reporting/groups",
                    params={"source": "product-library", "collection": "product-groups", "pageSize": 100, "page": page},
                    headers={"Authorization": "Bearer " + raw_token})
                assert response.status_code == 200 and response.json()["total"] == 101
                groups.extend(response.json()["items"])
            assert {item["id"] for item in groups} == set(group_ids)
            assert all(item["productCount"] == 3 for item in groups)
            restored = store_module.WorkflowStore(tmp_path / "older-restore.sqlite3", reporting_enabled=True)
            with restored.transaction():
                pass
            with pytest.raises(snapshot_module.SnapshotUnavailable):
                snapshot_module.SnapshotReconciler(pdc_engine, restored, client).reconcile()
            pdc_engine.dispose()
        client.close()
    finally:
        server.should_exit = True
        if thread.ident is not None:
            thread.join(timeout=10)
        listener.close()
        central_engine.dispose()
        reporting_engine.dispose()
        assert not thread.is_alive()
