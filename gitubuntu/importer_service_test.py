import os

import pytest

import gitubuntu.importer_service as target


@pytest.fixture
def state():
    return target.State(':memory:')


def test_can_instantiate_state():
    target.State(':memory:')


def test_state_persists(tmpdir):
    state_path = os.path.join(tmpdir, 'db')
    state = target.State(state_path)
    state.write_timestamps({
        'debian': target.Timestamp(time=4, link=None),
        'ubuntu': target.Timestamp(time=4, link=None),
    })
    state = target.State(state_path)
    assert state.read_timestamps(0)['debian'].time == 4


def test_default_timestamp(state):
    assert all([
        state.read_timestamps(2, current_time=1000000)[distro].time == 827200
        for distro in ['debian', 'ubuntu']
    ])


def test_empty_dump_request(state):
    assert state._dump_request() == set()


def test_request_imports(state):
    state.request_imports(['a'], request_time=1)
    assert state._dump_request() == set([('a', 1, 'needed', 20)])


def test_request_imports_updates_timestamps(state):
    timestamps = {
        'debian': target.Timestamp(time=1, link=None),
        'ubuntu': target.Timestamp(time=2, link=None),
    }
    state.request_imports(
        ['a'],
        request_time=1,
        timestamps=timestamps,
    )
    assert state.read_timestamps() == timestamps


def test_pending_import(state):
    state.request_imports(['a'], request_time=1)
    assert list(state.get_pending_imports()) == ['a']


def test_completed_request_removed_successfully(state):
    state.request_imports(['a', 'b'], request_time=1)
    state.mark_import_outcomes(2, ['a'], [])
    assert state._dump_request() == set([
        ('b', 1.0, 'needed', 20),
    ])
    state._normalize(state.db, assert_no_action=True)


def test_failed_request_marked_correctly(state):
    state.request_imports(['a', 'b'], request_time=1)
    state.mark_import_outcomes(2, [], ['a'])
    assert state._dump_request() == set([
        ('a', 1.0, 'error', 20),
        ('b', 1.0, 'needed', 20),
    ])


def test_request_gets_marked_running(state):
    state.request_imports(['a', 'b'], request_time=1)
    state.mark_running(['a'])
    assert state._dump_request() == set([
        ('a', 1.0, 'running', 20),
        ('b', 1.0, 'needed', 20),
    ])


def test_superseding(state):
    state.request_imports(['a', 'b'], request_time=1)
    state.request_imports(['a'], request_time=2)
    assert state._dump_request() == set([
        ('a', 2.0, 'needed', 20),
        ('b', 1.0, 'needed', 20),
    ])
    state._normalize(state.db, assert_no_action=True)

def test_unmark_running(state):
    state.request_imports(['a', 'b'], request_time=1)
    state.mark_running(['a'])
    state.unmark_running()
    state._normalize(state.db, assert_no_action=True)
    assert state._dump_request() == set([
        ('a', 1.0, 'error', 20),
        ('b', 1.0, 'needed', 20),
    ])
