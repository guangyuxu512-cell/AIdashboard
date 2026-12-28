from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, insert, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.modules.reporting.database import ReportingBase
from app.modules.reporting.models import ReportingEvent, ReportingSourceToken, ReportingWorkCurrent
from app.modules.reporting.schemas import EventCreate
from app.modules.reporting.service import ReportingService
from app.modules.reporting.system_activity import read_system_activity


NOW = datetime(2026, 12, 7, 1, 0, tzinfo=UTC)


@pytest.fixture
def store():
    engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
    ReportingBase.metadata.create_all(engine)
    factory, token = sessionmaker(engine), uuid4()
    with factory.begin() as session:
        for source in ('operations-center', 'product-library'):
            session.add(ReportingSourceToken(source=source, token_id=token))
    yield factory, token
    engine.dispose()


def emit(session, token, source, *, at, **updates):
    body = {'schemaVersion': '1.0', 'eventId': str(uuid4()), 'source': source, 'occurredAt': at}
    ReportingService(session).ingest(EventCreate.model_validate({**body, **updates}), token)


def counts(**values):
    result = {key: {'working': 0, 'waiting': 0, 'unknown': 0}
              for key in ('selection', 'writeback', 'collection', 'attributes', 'sourcing')}
    for name, state in values.items():
        result[name][state] += 1
    return result


def ops(session, token, group, sequence, status, *, at=NOW, active_counts=None, idle=False, lease=120):
    detail = {'stateSequence': sequence, 'aggregateIdle': idle, 'counts': active_counts or counts()}
    if not idle:
        detail['leaseUntil'] = (at + timedelta(seconds=lease)).isoformat()
    emit(session, token, 'operations-center', at=at.isoformat(), eventType='work.status',
         subject={'type': 'system-activity', 'id': group}, group={'id': group},
         action='system.activity', taskId='operations-activity:' + group, status=status, detail=detail)


def test_system_snapshot_expires_and_idle_does_not_claim_business_success(store):
    factory, token = store
    with factory() as session:
        ops(session, token, 'group-a', 1, 'working', active_counts=counts(selection='working'), lease=40)
        result = read_system_activity(session, now=NOW + timedelta(seconds=10))
        assert len(result.items) == 1
        assert read_system_activity(session, now=NOW, since=NOW).items == result.items
        assert not read_system_activity(session, now=NOW, since=NOW + timedelta(seconds=1)).items
        assert result.items[0].counts['selection'].working == 1
        assert result.items[0].working_until == NOW + timedelta(seconds=40)
        expired = read_system_activity(session, now=NOW + timedelta(seconds=41))
        assert expired.items[0].counts['selection'].working == 0
        assert expired.items[0].counts['selection'].unknown == 1
        ops(session, token, 'group-a', 2, 'completed', at=NOW + timedelta(seconds=42), idle=True)
        ended = read_system_activity(session, now=NOW + timedelta(seconds=43)).items
        assert len(ended) == 1 and ended[0].idle is True
        assert read_system_activity(session, now=NOW + timedelta(seconds=223)).items == []


def test_product_tasks_are_aggregated_without_claiming_an_ai_identity(store):
    factory, token = store
    with factory() as session:
        for task, status, at, detail in [
            ('one', 'working', NOW - timedelta(seconds=30),
             {'stateSequence': 1, 'leaseUntil': (NOW + timedelta(minutes=10)).isoformat()}),
            ('two', 'working', NOW - timedelta(seconds=200),
             {'stateSequence': 1, 'leaseUntil': (NOW + timedelta(minutes=10)).isoformat()}),
            ('three', 'waiting', NOW - timedelta(seconds=20), {'stateSequence': 1}),
        ]:
            emit(session, token, 'product-library', at=at.isoformat(), eventType='work.status',
                 subject={'type': 'product', 'id': task}, group={'id': 'group-b'}, taskId=task,
                 status=status, detail=detail)
        result = read_system_activity(session, now=NOW)
        item = result.items[0]
        assert item.source == 'product-library' and item.group_id == 'group-b'
        assert item.counts['product'].model_dump() == {'working': 1, 'waiting': 1, 'unknown': 1, 'paused': 0}
        assert item.working_until == NOW + timedelta(seconds=150)
        assert item.waiting_until == NOW + timedelta(seconds=100)


def test_old_unleased_selection_event_is_not_promoted_to_live_activity(store):
    factory, token = store
    with factory() as session:
        emit(session, token, 'operations-center', at=NOW.isoformat(), eventType='work.status',
             subject={'type': 'selection-run', 'id': 'old'}, group={'id': 'group-a'},
             action='selection.run', taskId='old', status='working', detail={'stateSequence': 2})
        assert read_system_activity(session, now=NOW + timedelta(seconds=1)).items == []


def test_invalid_aggregate_cannot_break_other_group_statuses_when_it_expires(store):
    factory, token = store
    with factory() as session:
        invalid = counts(selection='working')
        invalid['selection']['working'] = 2147483647
        invalid['selection']['unknown'] = 1
        ops(session, token, 'invalid-group', 1, 'working', active_counts=invalid, lease=10)
        ops(session, token, 'valid-group', 1, 'working', active_counts=counts(selection='working'))
        items = read_system_activity(session, now=NOW + timedelta(seconds=11)).items
        assert len(items) == 1
        assert items[0].group_id == 'valid-group'
        assert items[0].counts['selection'].working == 1


def test_retention_removes_only_old_noncurrent_system_snapshots(store):
    factory, token = store
    at = datetime.now(UTC)
    with factory() as session:
        ops(session, token, 'group-a', 1, 'working', at=at, active_counts=counts(selection='working'))
        ops(session, token, 'group-b', 1, 'working', at=at, active_counts=counts(selection='working'))
        emit(session, token, 'operations-center', at=at.isoformat(), eventType='item.result',
             subject={'type': 'candidate', 'id': 'product'}, taskId='operations-activity:group-a',
             action='collection.saved', status='completed')
        old = session.scalars(select(ReportingEvent)).all()
        for row in old:
            row.accepted_at = at - timedelta(days=2)
        old_snapshot = next(row for row in old if row.subject_type == 'system-activity' and row.group_id == 'group-a')
        old_payload, old_id = old_snapshot.payload, old_snapshot.event_id
        session.commit()
        ops(session, token, 'group-a', 2, 'working', at=at + timedelta(seconds=1),
            active_counts=counts(selection='working'))
        rows = session.scalars(select(ReportingEvent)).all()
        assert not any(row.event_id == old_id for row in rows)
        assert any(row.subject_type == 'candidate' for row in rows)
        assert any(row.subject_type == 'system-activity' and row.group_id == 'group-b' for row in rows)
        assert any(row.subject_type == 'system-activity' and row.group_id == 'group-a'
                   and row.state_sequence == 2 for row in rows)
        # A very late retry of a compacted event cannot roll back the current view.
        ReportingService(session).ingest(EventCreate.model_validate(old_payload), token)
        current = session.get(ReportingWorkCurrent, ('operations-center', 'operations-activity:group-a'))
        assert current.state_sequence == 2


def test_thousands_of_product_tasks_are_aggregated_by_real_group(store):
    factory, _ = store
    with factory.begin() as session:
        events, current = [], []
        for index in range(5000):
            event_id, task_id, group = str(uuid4()), f'task-{index}', f'group-{index % 10}'
            payload = {'schemaVersion': '1.0', 'eventId': event_id, 'eventType': 'work.status',
                'source': 'product-library', 'occurredAt': NOW.isoformat(), 'subject': {'type': 'product', 'id': task_id},
                'group': {'id': group}, 'taskId': task_id, 'status': 'working',
                'detail': {'stateSequence': 1, 'leaseUntil': (NOW + timedelta(minutes=10)).isoformat()}}
            events.append({'source': 'product-library', 'event_id': event_id, 'event_type': 'work.status',
                'occurred_at': NOW, 'accepted_at': NOW, 'subject_type': 'product', 'subject_id': task_id,
                'group_id': group, 'task_id': task_id, 'state_sequence': 1, 'status': 'working',
                'digest': 'a' * 64, 'payload': payload})
            current.append({'source': 'product-library', 'task_id': task_id, 'event_id': event_id,
                'group_id': group, 'state_sequence': 1, 'occurred_at': NOW, 'accepted_at': NOW})
        session.execute(insert(ReportingEvent), events)
        session.execute(insert(ReportingWorkCurrent), current)
    with factory() as session:
        items = read_system_activity(session, now=NOW + timedelta(seconds=10)).items
        assert len(items) == 10
        assert sum(item.counts['product'].working for item in items) == 5000
