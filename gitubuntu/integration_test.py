"""This module is for Python-based integration tests that don't belong anywhere
else."""

import subprocess

import pytest

# Let's not add yet another dependency just to get the Ubuntu release codename.
# Python deliberately doesn't have a long term support option for this, so use
# shell; the /etc/os-relaese spec is stable and implemented everywhere (see
# https://bugs.python.org/issue28167#msg316769).
ubuntu_codename = subprocess.getoutput('''
    test -f /etc/os-release && \
        . /etc/os-release && \
        test "$ID" = ubuntu && \
    echo "$VERSION_CODENAME"
    ''').strip()  # empty string if not Ubuntu
@pytest.mark.xfail(
    condition=(ubuntu_codename in ['bionic', 'cosmic']),
    reason='LP: #1796017',
)
def test_awk_runnable():
    '''Test that awk works. awk is used indirectly via quilt but has failed in
    the snap previously because of an interaction between the core snap, the
    awk binary and readline.
    '''
    subprocess.check_call(['awk', ''])
