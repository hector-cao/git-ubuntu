"""This module is for Python-based integration tests that don't belong anywhere
else."""

import subprocess

import pytest

def test_awk_runnable():
    '''Test that awk works. awk is used indirectly via quilt but has failed in
    the snap previously because of an interaction between the core snap, the
    awk binary and readline.
    '''
    subprocess.check_call(['awk', ''])
