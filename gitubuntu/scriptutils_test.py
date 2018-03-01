#!/usr/bin/env python3

import pytest

import gitubuntu.scriptutils as target

@pytest.mark.parametrize('pkgname, component, whitelist, blacklist, phasing_main, phasing_universe, expected', [
    ('jimtcl', 'universe', [], [], 1, 0, False),
    ('jimtcl', 'universe', [], [], 1, 100, True),
    ('jimtcl', 'universe', ['jimtcl',], [], 1, 0, True),
    ('linux', 'main', [], ['linux',], 100, 0, False),
    ('jimtcl', 'main', ['php7.2', 'apache2', 'bind9'], [], 0, 0, False),
    ('php7.2', 'main', ['php7.2', 'apache2', 'bind9'], [], 0, 0, True),
])
def test_should_import_srcpkg(
    pkgname,
    component,
    whitelist,
    blacklist,
    phasing_main,
    phasing_universe,
    expected,
):
    assert target.should_import_srcpkg(
        pkgname=pkgname,
        component=component,
        whitelist=whitelist,
        blacklist=blacklist,
        phasing_main=phasing_main,
        phasing_universe=phasing_universe,
    ) == expected
