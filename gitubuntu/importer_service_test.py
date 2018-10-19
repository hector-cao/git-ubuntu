import os

import gitubuntu.importer_service as target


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


def test_default_timestamp():
    state = target.State(':memory:')
    assert all([
        state.read_timestamps(2, current_time=1000000)[distro].time == 827200
        for distro in ['debian', 'ubuntu']
    ])
