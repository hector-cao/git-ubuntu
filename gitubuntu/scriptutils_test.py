#!/usr/bin/env python3

import pytest

import gitubuntu.scriptutils as target

@pytest.mark.parametrize('pkgname, component, phasing_main, phasing_universe, expected', [
    ('jimtcl', 'universe', 1, 0, False),
    ('jimtcl', 'universe', 1, 100, True),
])
def test_should_import_srcpkg(
    pkgname,
    component,
    phasing_main,
    phasing_universe,
    expected,
):
    assert target.should_import_srcpkg(
        pkgname=pkgname,
        component=component,
        phasing_main=phasing_main,
        phasing_universe=phasing_universe,
    ) == expected
