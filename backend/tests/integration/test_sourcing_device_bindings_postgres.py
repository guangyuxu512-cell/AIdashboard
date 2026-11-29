from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.modules.access.contracts import ActorContext
from app.modules.access.enums import DataScope
from app.modules.access.exceptions import SuperAccountRequiredError
from app.modules.access.models import Team
from app.modules.devices.models import Device, DeviceSourcingInstallation
from app.modules.devices.service import DeviceService

pytestmark = pytest.mark.integration


def test_binding_is_explicit_admin_only_and_concurrent_upserts_are_atomic(postgresql_engine):
    team, first, second, installation = uuid4(), uuid4(), uuid4(), uuid4()
    admin = ActorContext(user_id=uuid4(), user_display_name='test', team_id=None, membership_id=None,
                         role_code='super', data_scope=DataScope.ALL, is_super_account=True)
    member = ActorContext(user_id=uuid4(), user_display_name='test', team_id=team, membership_id=uuid4(),
                          role_code='member', data_scope=DataScope.TEAM)
    try:
        with Session(postgresql_engine) as session:
            session.add(Team(team_id=team, name=f'unified-{team.hex}'))
            session.flush()
            session.add_all([Device(device_id=first, team_id=team, display_name='first'),
                             Device(device_id=second, team_id=team, display_name='second')])
            session.commit()
            service = DeviceService(session)
            with pytest.raises(SuperAccountRequiredError):
                service.set_sourcing_binding(member, installation, first, 'PC-ONE')
            with pytest.raises(SuperAccountRequiredError):
                service.list_sourcing_bindings(member)
            assert session.get(DeviceSourcingInstallation, installation) is None
            service.set_sourcing_binding(admin, installation, first, 'PC-ONE')
            assert session.get(DeviceSourcingInstallation, installation).device_id == first

        def assign(device_id):
            with Session(postgresql_engine) as session:
                DeviceService(session).set_sourcing_binding(admin, installation, device_id, 'PC-ONE')

        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(assign, [first, second] * 10))
        with Session(postgresql_engine) as session:
            rows = list(session.scalars(select(DeviceSourcingInstallation).where(
                DeviceSourcingInstallation.installation_id == installation)))
            assert len(rows) == 1 and rows[0].device_id in {first, second}
            session.get(Device, rows[0].device_id).deleted_at = datetime.now(UTC)
            session.commit()
            assert not any(row.installation_id == installation for row in DeviceService(session).list_sourcing_bindings(admin))
    finally:
        with Session(postgresql_engine) as session:
            session.execute(delete(DeviceSourcingInstallation).where(DeviceSourcingInstallation.installation_id == installation))
            session.execute(delete(Device).where(Device.device_id.in_([first, second])))
            session.execute(delete(Team).where(Team.team_id == team))
            session.commit()
