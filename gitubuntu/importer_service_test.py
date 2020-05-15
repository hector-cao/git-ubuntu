import os
import sqlite3

import pytest

import gitubuntu.importer_service as target


@pytest.fixture
def state():
    return target.State(':memory:')


def inject_import_request(state, timestamp, reimport):
    """Inject a request into a state instance's database

    Since we haven't implemented requesting reimport via the API, this function
    allows us to do that for test purposes. It also supports regular imports so
    that we can unify the two cases for easier test parametrization.

    :param target.State state: the state instance
    :param timestamp: the timestamp of the request. This may be a float or an
        integer.
    :param bool reimport: if True, this is a reimport request; False means a
        regular import.
    :returns: None
    """
    cursor = state.db.cursor()
    cursor.execute(
        '''INSERT INTO request
            (srcpkg, timestamp, status, priority, reimport)
            VALUES ('a', ?, 'needed', 20, ?)''',
        (timestamp, bool(reimport))
    )
    # No need to commit for our tests in general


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
    assert state._dump_request() == set([('a', 1, 'needed', 20, 0)])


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


@pytest.mark.parametrize(['request_list', 'expected_result'], [
    ([0], ('a', False)),  # regular import -> request one regular import
    ([1], ('a', True)),  # reimport -> request one reimport
    ([0, 1], ('a', True)), # regular then reimport -> request the reimport
    ([1, 0], ('a', True)), # reimport then regular -> request the reimport
])
def test_get_pending_imports(state, request_list, expected_result):
    """State.get_pending_imports() should behave correctly

    :param target.State state: our pytest fixture that provides a target.State
        instance to test.
    :param list(int) request_list: for each monotonic pretend clock tick,
        whether a request at that time is for a reimport or a regular import. 0
        means regular; 1 means reimport, as mapped to the database reimport
        column.
    :param list expected_result: the expected return value of the
        get_pending_imports() method.
    """
    for request in enumerate(request_list):
        inject_import_request(state, *request)
    state._normalize(state.db)
    assert list(state.get_pending_imports()) == [expected_result]


def test_completed_request_removed_successfully(state):
    state.request_imports(['a', 'b'], request_time=1)
    state.mark_import_outcomes(2, [('a', False)], [])
    assert state._dump_request() == set([
        ('b', 1.0, 'needed', 20, 0),
    ])
    state._normalize(state.db, assert_no_action=True)


@pytest.mark.parametrize(['request_list', 'mark', 'expected_result'], [
    ([0, 1], (1, [('a', True)], []), {('a', 1.0, 'needed', 20, 1)}),
    ([0, 1], (2, [('a', True)], []), set()),
    ([1, 0], (1, [('a', True)], []), {('a', 1.0, 'needed', 20, 0)}),
    ([1, 0], (2, [('a', True)], []), set()),
    ([0, 1], (1, [('a', False)], []), {('a', 1.0, 'needed', 20, 1)}),
    ([0, 1], (2, [('a', False)], []), {('a', 1.0, 'needed', 20, 1)}),
    ([1, 0], (1, [('a', False)], []), {
        ('a', 0.0, 'needed', 20, 1),
        ('a', 1.0, 'needed', 20, 0),
    }),
    ([1, 0], (2, [('a', False)], []), {('a', 0.0, 'needed', 20, 1)}),
])
def test_correct_request_gets_marked_complete(
    state,
    request_list,
    mark,
    expected_result,
):
    """The correct request should get marked complete

    Regardless of reimport/regular import and timing inputs, the correct
    request should get marked complete on a call to the mark_import_outcomes()
    method.

    :param target.State state: our pytest fixture that provides a target.State
        instance to test.
    :param list(int) request_list: for each monotonic pretend clock tick,
        whether a request at that time is for a reimport or a regular import. 0
        means regular; 1 means reimport, as mapped to the database reimport
        column.
    :param tuple mark: the *args call to make to mark_import_outcomes().
    :param set expected_result: the expected return value of the
        _dump_request() method.
    """
    for request in enumerate(request_list):
        inject_import_request(state, *request)
    state._normalize(state.db)

    state.mark_import_outcomes(*mark)
    assert state._dump_request() == expected_result


def test_failed_request_marked_correctly(state):
    state.request_imports(['a', 'b'], request_time=1)
    state.mark_import_outcomes(2, [], [('a', False)])
    assert state._dump_request() == set([
        ('a', 1.0, 'error', 20, 0),
        ('b', 1.0, 'needed', 20, 0),
    ])


def test_request_gets_marked_running(state):
    state.request_imports(['a', 'b'], request_time=1)
    state.mark_running([('a', False)])
    assert state._dump_request() == set([
        ('a', 1.0, 'running', 20, 0),
        ('b', 1.0, 'needed', 20, 0),
    ])


@pytest.mark.parametrize(['reimport'], [(False,), (True,)])
def test_correct_request_gets_marked_running(state, reimport):
    """
    The correct request should get marked running

    Regardless of reimport/regular import inputs, the correct request should
    get marked running on a call to the mark_running() method.

    :param target.State state: our pytest fixture that provides a target.State
        instance to test.
    :param bool reimport: True if we are marking the reimport request as
        running; False if we are marking the regular request as running.
    """
    # Using this ordering, nothing gets superseded during normalization, so
    # this test can effectively check that the correct entry was marked running
    # because both entries will still exist in both cases.
    for request in enumerate([1, 0]):
        inject_import_request(state, *request)
    state._normalize(state.db)
    state.mark_running([('a', reimport)])
    assert state._dump_request() == set([
        ('a', float(not reimport), 'running', 20, int(reimport)),
        ('a', float(reimport), 'needed', 20, int(not reimport)),
    ])


def test_superseding(state):
    state.request_imports(['a', 'b'], request_time=1)
    state.request_imports(['a'], request_time=2)
    assert state._dump_request() == set([
        ('a', 2.0, 'needed', 20, 0),
        ('b', 1.0, 'needed', 20, 0),
    ])
    state._normalize(state.db, assert_no_action=True)


@pytest.mark.parametrize(['request_list', 'expected_result'], [
    (
        # regular followed by regular: first regular gets superseded
        [0, 0],
        [
            ('a', 0.0, 'superseded', 20, 0),
            ('a', 1.0, 'needed', 20, 0),
        ]
    ),
    (
        # reimport followed by reimport: first reimport gets superseded
        [1, 1],
        [
            ('a', 0.0, 'superseded', 20, 1),
            ('a', 1.0, 'needed', 20, 1),
        ]
    ),
    (
        # regular followed by reimport: regular gets superseded
        [0, 1],
        [
            ('a', 0.0, 'superseded', 20, 0),
            ('a', 1.0, 'needed', 20, 1),
        ]
    ),
    (
        # reimport followed by regular: nothing gets superseded
        [1, 0],
        [
            ('a', 0.0, 'needed', 20, 1),
            ('a', 1.0, 'needed', 20, 0),
        ]
    ),
])
def test_superseding_with_reimports(state, request_list, expected_result):
    """Superseding should correctly collapse regular against reimport requests

    :param target.State state: our pytest fixture that provides a target.State
        instance to test.
    :param list(int) request_list: for each monotonic pretend clock tick,
        whether a request at that time is for a reimport or a regular import. 0
        means regular; 1 means reimport, as mapped to the database reimport
        column.
    :param set expected_result: the expected return value of the
        _dump_request() method.
    """
    for request in enumerate(request_list):
        inject_import_request(state, *request)
    state._mark_superseded(state.db)
    assert state._dump_request() == set(expected_result)


def test_unmark_running(state):
    state.request_imports(['a', 'b'], request_time=1)
    state.mark_running([('a', False)])
    state.unmark_running()
    state._normalize(state.db, assert_no_action=True)
    assert state._dump_request() == set([
        ('a', 1.0, 'error', 20, 0),
        ('b', 1.0, 'needed', 20, 0),
    ])


def test_ensure_reimport_column_when_missing():
    """The reimport column should get added when not present"""
    db = sqlite3.connect(':memory:')
    db.cursor().execute('CREATE TABLE request (foo INTEGER NOT NULL)')
    target.State._ensure_reimport_column(db)
    cursor = db.cursor()
    cursor.execute('SELECT * FROM request')
    # The second column should have a name of 'reimport' now. See
    # https://www.python.org/dev/peps/pep-0249/#description
    assert cursor.description[1][0] == 'reimport'


def test_ensure_reimport_column_when_present():
    """The reimport column should not get added when already present"""
    db = sqlite3.connect(':memory:')
    db.cursor().execute('CREATE TABLE request (reimport INTEGER NOT NULL)')
    target.State._ensure_reimport_column(db)
    cursor = db.cursor()
    cursor.execute('SELECT * FROM request')
    # There should still only be one column
    # https://www.python.org/dev/peps/pep-0249/#description
    assert len(cursor.description) == 1
