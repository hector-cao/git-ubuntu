import collections

import keyring
import pytest
from gitubuntu.source_information import derive_codename_from_series
from gitubuntu import source_information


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


@pytest.mark.parametrize('codename', [
    'eoan',
    'feisty',
    'sid',
    'bionic'
])
def test_derive_codename_from_series_as_codenames(codename):
    """Test that series names matching codenames return the codename

    For both Debian and Ubuntu, when looking up the codename for
    a series, if we passed in a codename verify that codename gets
    returned, as expected.
    """
    assert derive_codename_from_series(codename) == codename


@pytest.mark.parametrize('alias,codename', [
    ('unstable', 'sid'),
    ('experimental', 'experimental')
])
def test_derive_codename_from_series_as_aliases(alias, codename):
    """Test that aliases as series names are converted to codenames

    Debian (only) allows using aliases for codenames, such as stable,
    unstable, and so on.  The aliases can be pointed at different
    codenames over time as things develop, however two aliases, unstable
    and experimental, always point consistently to specific codenames
    (sid and experimental, respectively).  This test verifies that the
    alias conversion works as expected for these two special cases.
    """
    assert derive_codename_from_series(alias) == codename


@pytest.mark.parametrize('bad_codename', [
    None,
    0,
    123,
    '',
    '0',
    '12345',
    'invalid',
    'beaver',
    'dapper hardy lucid precise trusty xenial bionic',
    'buster buster buster',
    'stablestable'
    ])
def test_derive_codename_from_invalid_series(bad_codename):
    """Tests that passing erroneous values raises expected ValueError exception"""
    with pytest.raises(ValueError):
        derive_codename_from_series(bad_codename)


@pytest.mark.parametrize('series,codename', [
    ('unstable', 'sid'),
    ('experimental', 'experimental'),
    pytest.param('bionic', 'bionic', marks=pytest.mark.xfail(reason="strict codename checking"))
    ])
def test_derive_codename_from_broken_distro_info(monkeypatch, series, codename):
    """Test for proper lookup of Ubuntu codenames

    Coverity discovered a cut-and-paste error in
    derive_codename_from_series() where Ubuntu codenames were being
    looked up against Debian instead of Ubuntu.  Fortunately,
    DistroInfo's codename() implementation simply returns codenames it
    doesn't recognize, so in practice the behavior would work as
    expected.  However, we can't count on DistroInfo's permissiveness.

    This test uses a stricter implementation of DebianDistroInfo that
    refuses to pass-thru incorrect codenames.
    """
    MockDistroRelease = collections.namedtuple(
        'MockDistroRelease', 'version,codename,series,created,release,eol'
    )

    class MockDebianDistroInfo:
        """A simplified version of DebianDistroInfo with hardcoded data

        This mock provides a reduced implementation of DebianDistroInfo,
        with the release CSV information included directly in the class
        rather than loading from an external file.

        Additionally, it provides a stricter implementation of the
        codename() routine that throws an exception when looking up
        invalid release names.
        """
        def __init__(self):
            # Snipped data from distro-info-data
            data = [
                '3.0,Woody,woody,2000-08-15,2002-07-19,2006-06-30',
                '6.0,Squeeze,squeeze,2009-02-14,2011-02-06,2014-05-31',
                '9,Stretch,stretch,2015-04-25,2017-06-17,',
                '12,Bookworm,bookworm,2021-08-01,,',
                ',Sid,sid,1993-08-16,,',
                ',Experimental,experimental,1993-08-16,,',
                ]
            self._releases = [MockDistroRelease(*row.split(',')) for row in data]

        def all(self):
            """List codenames of all known distributions."""
            return [x.series for x in self._releases]

        def valid(self, codename):
            return (codename in self.all()) or (codename in ['unstable', 'testing'])

        def codename(self, release, date=None, default=None):
            if release == 'unstable':
                return 'sid'
            elif release == 'experimental':
                return 'experimental'
            elif not self.valid(codename):
                raise ValueError("Provided codename is not valid for Debian")
            else:
                raise NotImplementedError()

    # Replace the DebianDistroInfo object with our mock,
    # but leave the UbuntuDistroInfo object as-is.
    monkeypatch.setattr(source_information, "_ddi", MockDebianDistroInfo())

    assert derive_codename_from_series(series) == codename
