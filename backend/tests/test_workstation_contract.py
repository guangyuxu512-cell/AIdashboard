from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.modules.workstations.api import _workstation_authenticator, _workstation_enabled
from app.modules.workstations.schemas import WorkstationRegistration, WorkstationReport


def test_real_app_prerelease_version_is_preserved():
    value = "0.6.0-dev.109+build.1"
    assert WorkstationRegistration(instance_id=uuid4(), app_version=value).app_version == value


@pytest.mark.parametrize("legacy,native,expected", [(False, None, False), (True, None, True),
    (False, True, True), (True, False, False)])
def test_workstation_switch_is_independent_but_inherits_when_unspecified(legacy, native, expected):
    settings = Settings(_env_file=None, application_worker_precheck_enabled=legacy,
                        application_workstation_precheck_enabled=native,
                        application_worker_precheck_clients_file="legacy.json",
                        application_workstation_precheck_clients_file="native.json")
    assert _workstation_enabled(settings) is expected
    auth = _workstation_authenticator(settings)
    assert auth.enabled is expected and str(auth.path) == "native.json"
    fallback = settings.model_copy(update={"application_workstation_precheck_clients_file": None})
    assert str(_workstation_authenticator(fallback).path) == "legacy.json"


@pytest.mark.parametrize("version", ["v0.6.0", "0.6", "01.2.3", "1.2.3-01", "1.2.3-", "1.2.3+", "1.2.3\n"])
def test_rejects_invalid_app_versions(version):
    with pytest.raises(ValidationError):
        WorkstationRegistration(instance_id=uuid4(), app_version=version)


def test_report_rejects_secret_fields_and_ambiguous_inventory():
    instance, installation = str(uuid4()), str(uuid4())
    base = {"instance_id": instance, "generation": 1, "sequence": 1,
            "capabilities": [{"skill_id": "douyin.category_schema", "version": "2.0.3"}]}
    shop = {"localShopId": "local", "platformShopId": "123", "shopName": "shop",
            "platform": "douyin", "sessionStored": True, "sessionRevision": "a" * 64}
    for extra in ({"cookie": "synthetic"}, {"session": "synthetic"}, {"token": "synthetic"}):
        with pytest.raises(ValidationError):
            WorkstationReport.model_validate({**base, "inventory": {"available": True,
                "installation_id": installation, "shops": [{**shop, **extra}]}})
    with pytest.raises(ValidationError):
        WorkstationReport.model_validate({**base, "inventory": {"available": "true", "installation_id": installation}})
    with pytest.raises(ValidationError):
        WorkstationReport.model_validate({**base, "inventory": {"available": True,
            "installation_id": installation, "shops": [{**shop, "sessionStored": "true"}]}})
    with pytest.raises(ValidationError):
        WorkstationReport.model_validate({**base, "inventory": {"available": False,
            "installation_id": installation, "shops": [shop]}})
    with pytest.raises(ValidationError):
        WorkstationReport.model_validate({**base, "capabilities": base["capabilities"] * 2})
    with pytest.raises(ValidationError):
        WorkstationReport.model_validate({**base, "device_id": str(uuid4())})
