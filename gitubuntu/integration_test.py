"""This module is for Python-based integration tests that don't belong anywhere
else."""

import os
import subprocess

import pytest

import gitubuntu.apt_repo

def test_awk_runnable():
    '''Test that awk works. awk is used indirectly via quilt but has failed in
    the snap previously because of an interaction between the core snap, the
    awk binary and readline.
    '''
    subprocess.check_call(['awk', ''])


def test_sed_runnable():
    '''Test that sed works. sed is used indirectly via
    git-ubuntu.reconstruct-changelog, so this mirrors the test_awk_runnable()
    test above. However "sed" on its own waits for input indefinitely, so we
    use --version.
    '''
    subprocess.check_call(['sed', '--version'])


def test_update_maintainer(tmpdir):
    '''update-maintainer should adjust debian/control as expected'''
    debian_dir = tmpdir.join('debian')
    control_file = debian_dir.join('control')
    control_file.write_text(
        '''Source: test
Maintainer: Test Maintainer <test@example.com>
''',
        ensure=True,
        encoding='utf-8',
    )
    debian_dir.join('changelog').write_text(
        '''test (1) UNRELEASED; urgency=medium
  * Test change.

 -- Test Maintainer <test@example.com>  Tue, 01 Jun 2021 14:09:49 +0000
''',
        ensure=True,
        encoding='utf-8',
    )
    subprocess.check_call(['update-maintainer'], cwd=tmpdir)
    lines = control_file.readlines()
    assert (
        "XSBC-Original-Maintainer: Test Maintainer <test@example.com>\n"
        in lines
    )


def test_gpg_public_key_list(tmpdir):
    '''Test that some known signing keys are present in our default set of
    keyrings. See LP: #1801725.
    '''
    os.chmod(tmpdir, 0o700)  # suppress gpg warnings on permissions
    EXPECTED_KEYIDS = frozenset(['871920D1991BC93C'])
    actual_keyids = set()
    for keyring_path in gitubuntu.apt_repo.DEFAULT_TRUSTED_KEYRING_PATHS:
        output = subprocess.check_output([
                'gpg',
                '-q',
                '--homedir', tmpdir,
                '--keyring', keyring_path,
                '--list-keys',
                '--with-colons'
            ],
            universal_newlines=True,
        )
        for line in output.splitlines():
            fields = line.split(':')
            type_field = fields[0]
            if type_field == 'pub':
                id_field = fields[4]
                actual_keyids.add(id_field)
    assert EXPECTED_KEYIDS.issubset(actual_keyids)
