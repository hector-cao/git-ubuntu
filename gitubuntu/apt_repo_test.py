import itertools
import io
import os
import subprocess
import tempfile
import unittest.mock
import urllib.error

import pkg_resources
import pytest
import shutil

import gitubuntu.apt_repo as target


@pytest.fixture(scope='session')
def trustedkeys():
    with tempfile.TemporaryDirectory() as tmp_path:
        env = dict(os.environ)
        env['GNUPGHOME'] = tmp_path
        trustedkeys_path = os.path.join(tmp_path, 'trustedkeys.gpg')
        subprocess.check_call(
            [
                'gpg',
                '--no-default-keyring',
                '--keyring', trustedkeys_path,
                '--agent-program', shutil.which(
                    'gpg-agent', path=os.getenv('PATH', os.defpath)
                ),
                '--import',
                    pkg_resources.resource_filename(
                        'gitubuntu', 'apt_repo_test/pubkey.asc'
                    ),
            ],
            env=env,
        )
        yield trustedkeys_path


EXPECTED_REPOSITORY_NOT_FOUND_ERROR = [
    'nosig.bare',
    'nothing',
]

EXPECTED_SIGNATURE_VERIFICATION_ERROR = [
    'nosig.detached-empty',
    'nosig.inline',
    'inline.attackersig',
    'inline.badsig',
    'detached.badsig',
    'detached.attackersig',
]

EXPECTED_HASH_VERIFICATION_ERROR = [
    'by-hash.badfile',
    'no-hash.badfile',
]

EXPECTED_SUCCESS = [
    'detached.by-hash',
    'inline.by-hash',
    'inline.no-hash',
]

SEPARATELY_TESTED = [
    'inline.injection',  # test_no_injection
]

ALL_TEMPLATES_TESTED = frozenset(itertools.chain(
    EXPECTED_SUCCESS,
    EXPECTED_REPOSITORY_NOT_FOUND_ERROR,
    EXPECTED_SIGNATURE_VERIFICATION_ERROR,
    EXPECTED_HASH_VERIFICATION_ERROR,
    SEPARATELY_TESTED,
))


def test_all_examples_covered():
    # Check that we have a test for every example apt repository provided in
    # gitubuntu/apt_repo_test/. All directories under there are assumed to be
    # apt repository examples. If there's a directory not listed in
    # ALL_TEMPLATES_TESTED, then we must accidentally not be testing it.
    examples_path = pkg_resources.resource_filename(
        'gitubuntu',
        'apt_repo_test',
    )
    for basename in os.listdir(examples_path):
        example_path = os.path.join(examples_path, basename)
        assert (
            not os.path.isdir(example_path) or basename in ALL_TEMPLATES_TESTED
        )


def get_example_url(example_name):
    return ''.join([
        'file://',
        pkg_resources.resource_filename('gitubuntu', 'apt_repo_test'),
        '/',
        example_name,
    ])


def get_release_obj(trustedkeys, example_name):
    return target.Release.from_base_url(
        get_example_url(example_name),
        suite='bionic',
        trusted_keyring_paths=[trustedkeys],
    )


@pytest.mark.parametrize('example_name', EXPECTED_SUCCESS)
def test_success(trustedkeys, example_name):
    release = get_release_obj(trustedkeys, example_name)
    contents = release.get_file_bytes('main/source/Sources').decode()
    assert contents == "sources-content\n"


@pytest.mark.parametrize('example_name', EXPECTED_REPOSITORY_NOT_FOUND_ERROR)
def test_nosig(trustedkeys, example_name):
    with pytest.raises(target.RepositoryNotFoundError):
        release = get_release_obj(trustedkeys, example_name)


@pytest.mark.parametrize('example_name', EXPECTED_SIGNATURE_VERIFICATION_ERROR)
def test_badsig(trustedkeys, example_name):
    with pytest.raises(target.SignatureVerificationError):
        release = get_release_obj(trustedkeys, example_name)


@pytest.mark.parametrize('example_name', EXPECTED_HASH_VERIFICATION_ERROR)
def test_badfile(trustedkeys, example_name):
    release = get_release_obj(trustedkeys, example_name)
    with pytest.raises(target.HashVerificationError):
        release.get_file_bytes('main/source/Sources')


def test_no_injection(trustedkeys):
    release = get_release_obj(trustedkeys, 'inline.injection')
    assert 'Injected' not in release.deb822


def test_has_file(trustedkeys):
    release = get_release_obj(trustedkeys, 'inline.by-hash')
    assert release.has_file('main/source/Sources')
    assert not release.has_file('nonexistent')


def test_max_release_fetch_size(tmpdir):
    # Check that maybe_fetch_release_url really does limit the size of the data
    # read. We do this by creating a local URL that has more data than the size
    # limit. The test data size is deliberately hardcoded here to protect
    # against accidental changes to the constant in the code under test. If the
    # constant ever needs to be increased, then the value hardcoded in this
    # test will also need to be changed.
    #
    # If the maybe_fetch_release_url is ever factored out, a new test should be
    # written to replace this test to ensure that the refactored code is not
    # vulnerable to a resource exhaustion DoS.
    large_data = (17 * 1024 * 1024) * b'x'
    bigfile_path = str(tmpdir.join('bigfile'))
    with open(bigfile_path, 'wb') as fobj:
        fobj.write(large_data)
        fobj.close()
    bigfile_url = "file://" + os.path.abspath(bigfile_path)
    read_data = target._maybe_fetch_release_url(bigfile_url)
    assert len(read_data) < len(large_data)


# Cases where maybe_fetch_release_url should return None (404 in the case of an
# http:// or https:// URL, and FileNotFoundError for a file:// URL)
@pytest.mark.parametrize('exception', [
    (urllib.error.HTTPError(
        url=None,
        code=404,
        msg=None,
        hdrs=None,
        fp=io.BytesIO(),  # workaround for LP: #1924983
    )),
    (urllib.error.URLError(reason=FileNotFoundError())),
])
@unittest.mock.patch('urllib.request.urlopen')
def test_maybe_fetch_release_url_not_found(mock_urlopen, exception):
    mock_urlopen().read.side_effect = exception
    assert target._maybe_fetch_release_url(None) is None


# Cases where maybe_fetch_release_url should pass through the exception (an
# HTTPError where the response is not a 404, a URLError where the reason isn't
# FileNotFoundError, and for any other exception).
@pytest.mark.parametrize('exception', [
    (urllib.error.HTTPError(
        url=None,
        code=403,
        msg=None,
        hdrs=None,
        fp=io.BytesIO(),  # workaround for LP: #1924983
    )),
    (urllib.error.URLError(reason=None)),
    (Exception()),
])
@unittest.mock.patch('urllib.request.urlopen')
def test_maybe_fetch_release_url_other_error(mock_urlopen, exception):
    mock_urlopen().read.side_effect = exception
    with pytest.raises(type(exception)):
        target._maybe_fetch_release_url(None)


# If subprocess.check_call does nothing, that is like running gpgv that returns
# an exit status of 0 but doesn't write anything to the path specified by
# --output. In the case of an inline signature, this should raise a
# RuntimeError.
@unittest.mock.patch('subprocess.check_call')
def test_gpgv_no_output(trustedkeys):
    with pytest.raises(RuntimeError):
        target._verify(b'', trusted_keyring_paths=trustedkeys)
