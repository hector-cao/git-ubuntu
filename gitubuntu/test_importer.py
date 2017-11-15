from unittest.mock import sentinel

import pytest

import gitubuntu.importer as target


@pytest.mark.parametrize('head_versions,expected', [
    (
        {
            'prefix/ubuntu/trusty': (sentinel.a, '1.0-1'),
        },
        {
            'prefix/ubuntu/trusty-devel': sentinel.a,
            'prefix/ubuntu/devel': sentinel.a,
        }
    ),
    (
        {
            'prefix/ubuntu/trusty': (sentinel.t, '1.0-1'),
            'prefix/ubuntu/xenial': (sentinel.x, '1.0-2'),
            'prefix/ubuntu/yakkety': (sentinel.y, '1.0-3'),
        },
        {
            'prefix/ubuntu/trusty-devel': sentinel.t,
            'prefix/ubuntu/xenial-devel': sentinel.x,
            'prefix/ubuntu/yakkety-devel': sentinel.y,
            'prefix/ubuntu/devel': sentinel.y,
        }
    ),
    (
        {
            'prefix/ubuntu/trusty': (sentinel.t, '1.0-1'),
            'prefix/ubuntu/trusty-security': (sentinel.ts, '1.0-1.2'),
            'prefix/ubuntu/trusty-proposed': (sentinel.tp, '1.0-1.1'),
        },
        {
            'prefix/ubuntu/trusty-devel': sentinel.ts,
            'prefix/ubuntu/devel': sentinel.ts,
        }
    ),
])
def test_devel_branch_updates(head_versions, expected):
    result = target._devel_branch_updates(
        'prefix/',
        head_versions,
        ['yakkety', 'xenial', 'trusty'],
    )
    assert set(result) == set(expected.items())
