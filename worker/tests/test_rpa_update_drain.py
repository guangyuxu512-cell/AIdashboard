import asyncio
from datetime import UTC, datetime, timedelta
import json
import time
from types import SimpleNamespace
from uuid import uuid4

from app.contracts import WorkerTask
from app.rpa_update_drain import RpaUpdateDrain
from app.worker import Worker


def write_request(root, nonce, expires_ms):
    directory = root / "rpa-app-update"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "drain-request.json").write_text(
        json.dumps({"nonce": nonce, "expires_ms": expires_ms}), encoding="utf-8")


def test_expired_or_malformed_request_never_blocks_work(tmp_path):
    drain = RpaUpdateDrain(tmp_path)
    now = int(time.time() * 1000)
    assert drain.requested() is None
    for nonce, expiry in [("x", now + 30000), ("a" * 32, now - 1), ("a" * 32, now + 700000)]:
        write_request(tmp_path, nonce, expiry)
        assert drain.requested() is None
    write_request(tmp_path, "a" * 32, now + 30000)
    assert drain.requested() == "a" * 32
    assert not drain.acknowledge("b" * 32)
    assert drain.acknowledge("a" * 32)
    ack = json.loads((tmp_path / "rpa-app-update" / "drain-ack.json").read_text())
    assert ack["nonce"] == "a" * 32 and ack["pid"] > 0


def test_drain_waits_for_active_precheck_and_resumes_claiming(tmp_path, monkeypatch):
    async def exercise():
        stop, started, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()
        task = WorkerTask(task_id=uuid4(), skill_id="douyin.category_schema", input={},
                          lease_until=datetime.now(UTC) + timedelta(minutes=1))
        claims = []

        class Client:
            async def claim(self):
                claims.append("claim")
                return task if len(claims) == 1 else None
            async def claim_precheck(self):
                claims.append("parallel")
                return None
            async def close(self):
                pass

        settings = SimpleNamespace(runtime_root=tmp_path, base_update_interval_seconds=30,
                                   poll_interval_seconds=0.02)
        worker = Worker(settings, Client(), SimpleNamespace(can_claim=lambda: True))

        async def background(event):
            await event.wait()
        async def deliver():
            return True
        async def refresh():
            pass
        async def execute(claimed):
            started.set()
            await finish.wait()
            worker._active_task_ids.discard(claimed.task_id)

        monkeypatch.setattr(worker, "_heartbeat_supervisor", background)
        monkeypatch.setattr(worker, "_deliver_pending_terminals", deliver)
        monkeypatch.setattr(worker, "_refresh_capabilities_if_due", refresh)
        monkeypatch.setattr(worker, "_execute_claimed_task", execute)
        running = asyncio.create_task(worker.run(stop))
        await asyncio.wait_for(started.wait(), 1)
        nonce = "b" * 32
        write_request(tmp_path, nonce, int(time.time() * 1000) + 30000)
        await asyncio.sleep(0.1)
        count = len(claims)
        assert not (tmp_path / "rpa-app-update" / "drain-ack.json").exists()
        await asyncio.sleep(0.1)
        assert len(claims) == count
        finish.set()
        for _ in range(100):
            if (tmp_path / "rpa-app-update" / "drain-ack.json").exists():
                break
            await asyncio.sleep(0.02)
        assert json.loads((tmp_path / "rpa-app-update" / "drain-ack.json").read_text())["nonce"] == nonce
        assert len(claims) == count
        (tmp_path / "rpa-app-update" / "drain-request.json").unlink()
        for _ in range(100):
            if len(claims) > count:
                break
            await asyncio.sleep(0.02)
        assert len(claims) > count
        stop.set()
        await asyncio.wait_for(running, 2)

    asyncio.run(exercise())
