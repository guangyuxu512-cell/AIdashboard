import asyncio
import os
import base64
import logging
import signal

from pydantic import ValidationError

from app.client import WorkerApiClient
from app.capability_host import CapabilityHost
from app.capability_runtime import CapabilityRuntime
from app.capability_updates import CapabilityUpdater
from app.release_trust import packaged_capability_public_key
from app.config import WorkerSettings, get_settings
from app.executors import (
    ExecutorRouter,
    PythonExecutor,
)
from app.runtime_events import (
    BackendEventReporter,
    LocalRuntimeState,
    RuntimeEventBuffer,
    RuntimeEventBus,
)
from app.logging_config import configure_logging
from app.single_instance import WorkerAlreadyRunningError, WorkerSingleInstance
from app.local_config import WorkerConfigurationError
from app.process_control import WorkerProcessState
from app.skills import registry
from app.skills.registry import SkillRuntime
from app.worker import Worker
from app.task_images import TaskImagePreparer
from app.rpa_session_bridge import RpaAutoBridge, default_rpa_data_directory
from app.rpa_release_trust import signed_rpa_helper_digests
from app.base_updates import BaseUpdater
from app.base_update_handoff import TRIAL_ENV, confirm_trial
from app.version import WORKER_VERSION


async def run_worker(settings: WorkerSettings) -> None:
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signal_name in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(signal_name, stop_event.set)
        except NotImplementedError:
            pass
    client = WorkerApiClient(settings)
    rpa_bridge = None
    capability_runtime = None
    base_updater = None
    base_public_key = packaged_capability_public_key()
    if settings.base_auto_update_enabled and base_public_key is not None:
        base_updater = BaseUpdater(settings.runtime_root.resolve() / "base-releases", base_public_key, WORKER_VERSION)
    if settings.capability_public_key_b64 is not None or packaged_capability_public_key() is not None:
        try:
            public_key = packaged_capability_public_key() or base64.b64decode(settings.capability_public_key_b64, validate=True)
            updater = CapabilityUpdater(settings.runtime_root.resolve() / "capability-packages", public_key, 1)
            try:
                rpa_data = default_rpa_data_directory()
                rpa_bridge = RpaAutoBridge(rpa_data, lambda: updater.trusted_rpa_digests()
                    | signed_rpa_helper_digests(rpa_data, public_key))
            except Exception:
                logging.getLogger(__name__).warning("RPA session bridge is not configured")
            capability_runtime = CapabilityRuntime(updater, CapabilityHost(settings.device_id, client, rpa_bridge),
                                                   reserved_ids=[item.skill_id for item in registry.descriptors()])
            capability_runtime.refresh()
        except Exception:
            logging.getLogger(__name__).warning("Capability package configuration is invalid")
            capability_runtime = None
    event_bus = RuntimeEventBus()
    event_buffer = RuntimeEventBuffer(settings.event_buffer_capacity)
    local_runtime_state = LocalRuntimeState(
        path=settings.runtime_status_path,
        device_id=settings.device_id,
        device_display_name=settings.device_display_name,
        server_url=str(settings.server_url).rstrip("/"),
    )
    event_bus.subscribe(event_buffer.append)
    event_bus.subscribe(local_runtime_state.consume)
    event_reporter = BackendEventReporter(
        client,
        event_buffer,
        flush_interval_seconds=settings.event_flush_interval_seconds,
        batch_size=settings.event_batch_size,
        retry_count=settings.event_flush_retry_count,
    )
    executor = ExecutorRouter(
        registry,
        {
            SkillRuntime.PYTHON: PythonExecutor(
                settings.runtime_root,
                event_bus,
                device_id=settings.device_id,
                images_dir=settings.images_dir,
                skill_registry=registry,
            ),
        },
    )
    worker = Worker(
        settings,
        client,
        executor,
        event_bus,
        event_reporter,
        local_runtime_state,
        skill_registry=registry,
        image_preparer=TaskImagePreparer(settings.images_dir, client),
        capability_runtime=capability_runtime,
        rpa_bridge=rpa_bridge,
        base_updater=base_updater,
    )
    trial = os.environ.get(TRIAL_ENV)
    if trial and (base_updater is None or not await confirm_trial(base_updater, worker, trial)):
        await client.close()
        return
    await worker.run(stop_event)


def main() -> int:
    try:
        settings = get_settings()
        configure_logging(settings)
        with WorkerSingleInstance(settings.device_id), WorkerProcessState(
            settings.device_id,
        ):
            asyncio.run(run_worker(settings))
    except KeyboardInterrupt:
        return 0
    except WorkerAlreadyRunningError:
        logging.getLogger(__name__).error(
            "Worker is already running for this Device identity",
        )
        return 3
    except ValidationError as error:
        logging.basicConfig(level=logging.ERROR)
        logging.getLogger(__name__).error(
            "Worker configuration is invalid: %s",
            error.errors(include_input=False),
        )
        return 2
    except WorkerConfigurationError as error:
        logging.basicConfig(level=logging.ERROR)
        logging.getLogger(__name__).error("Worker configuration error: %s", error)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
