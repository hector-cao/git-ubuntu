import keyring
import pytest


@pytest.mark.xfail
def test_keyring_backend_found():
    """Test that the keyring module can find a suitable backend

    In LP: #1794041, keyring 15.0.0 removed keyring.util.escape; keyrings.alt
    started using its own version in keyrings.alt 3.1. Since git-ubuntu's
    setup.py mandated keyrings.alt 2.3 but specified no requirement for keyring
    itself, this led to an old keyrings.alt being used against a newer
    keyring, which failed because keyring.util.escape was no longer defined
    anywhere.

    The real requirement we have is that _some_ keyring is available. Since the
    keyring module might choose any backend, the real test we need here is to
    ensure that the keyring module didn't fail to find any backend. It has a
    specific "fail" backend for this, so we test here that this isn't the one
    it "found".

    Unfortunately this is a little brittle in case backend arrangements inside
    the keyring module changes, but there doesn't seem to be specified
    mechanism in the API to determine if a backend keyring has been found
    successfully.
    """
    k = keyring.get_keyring()
    assert not isinstance(k, keyring.backends.fail.Keyring)
