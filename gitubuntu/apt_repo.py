import errno
import functools
import hashlib
import os
import subprocess
import tempfile
import urllib.request

import debian.deb822

# This file is security sensitive since it deals with untrusted inputs. To keep
# it easier to verify, please avoid dependencies on other parts of the project
# and keep the code separate in this module (ie. don't tangle it with other
# non-security-sensitive code).


_DEFAULT_TRUSTED_KEYRING_PATHS = [
    '/usr/share/keyrings/debian-archive-keyring.gpg',
    '/usr/share/keyrings/debian-archive-removed-keys.gpg',
    '/usr/share/keyrings/ubuntu-archive-keyring.gpg',
    '/usr/share/keyrings/ubuntu-archive-removed-keys.gpg',
]
if 'git-ubuntu' in os.getenv('SNAP_NAME', ''):
    DEFAULT_TRUSTED_KEYRING_PATHS = [
        os.path.join(os.getenv('SNAP', path))
        for path in _DEFAULT_TRUSTED_KEYRING_PATHS
    ]
else:
    DEFAULT_TRUSTED_KEYRING_PATHS = _DEFAULT_TRUSTED_KEYRING_PATHS

HASH = 'SHA256'
HASH_FUNC = lambda x: hashlib.sha256(x).hexdigest()

# 16 MiB to prevent DoS; current InRelease is ~256 kiB. This is only used for
# Release{.gpg} and InRelease files. Once we have the release file and have
# validated it, the size of other files are known and authenticated.
MAX_RELEASE_FETCH = 1024*1024*16


class RepositoryNotFoundError(RuntimeError): pass
class SignatureVerificationError(RuntimeError): pass
class HashVerificationError(RuntimeError): pass


def _maybe_fetch_release_url(url):
    """Return bytes of a release file URL, or None if not found.

    :param str url: Release file URL
    :rtype: bytes

    Any exceptions from the underlying urllib calls, apart from file not found
    errors, are passed through without modification.

    A urllib exception that represents a file not found error is returned as
    None.
    """
    try:
        # Do not read more than a reasonable amount to prevent a memory DoS
        data = urllib.request.urlopen(url).read(MAX_RELEASE_FETCH)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    except urllib.error.URLError as e:
        if isinstance(e.reason, FileNotFoundError):
            return None
        raise
    else:
        return data


def _write_file_bytes(path, data):
    """Write the given data to a file path.

    :param str path: filesystem path to write to.
    :param bytes data: data to write.
    :rtype None
    """
    with open(path, 'wb') as f:
        f.write(data)


def _verify(
    unverified_data,
    detached_signature=None,
    trusted_keyring_paths=None,
):
    """Verify a signature on some data.

    :param bytes unverified_data: data to verify, which may include an inline
        signature.
    :param bytes detached_signature: detached signature data, or None if the
        signature is expected inline.
    :param list(str) trusted_keyring_paths: filesystem paths to gpg keyrings to
        trust. If the data has been signed by a key in one of these keyrings
        and the signature is valid, the data is immediately treated as
        verified, regardless of key signatures or trust paths. Defaults to
        DEFAULT_TRUSTED_KEYRING_PATHS defined elsewhere in this module.
    :rtype: bytes
    :returns: the verified data. This should be used by the caller in favour of
        the input data as clearsigned data can include unverified parts.
    :raises SignatureVerificationError: on signature validation failure or some
        other problem with gpgv.
    :raises RuntimeError: if gpgv does not produce the verified output from an
        inline signature.
    """
    trusted_keyring_paths = (
        trusted_keyring_paths or DEFAULT_TRUSTED_KEYRING_PATHS
    )
    with tempfile.TemporaryDirectory() as tmpdir:
        unverified_data_path = os.path.join(tmpdir, 'unverified-data')
        verified_data_path = os.path.join(tmpdir, 'verified-data')
        _write_file_bytes(unverified_data_path, unverified_data)
        if detached_signature is None:
            args = [unverified_data_path]
        else:
            sig_path = os.path.join(tmpdir, 'sig')
            _write_file_bytes(sig_path, detached_signature)
            args = [sig_path, unverified_data_path]
        cmd = [
            'gpgv',
            '-q',
            '--output', verified_data_path,
        ] + [
            '--keyring=%s' % keyring
            for keyring in trusted_keyring_paths
        ] + args
        try:
            subprocess.check_call(cmd)
        except subprocess.CalledProcessError:
            raise SignatureVerificationError()

        # The data has been verified at this point. Now we return the data that
        # was actually verified.

        if os.path.exists(verified_data_path):
            # The verified data has been supplied by the gpgv command to the
            # file given by the --output option.
            with open(verified_data_path, 'rb') as f:
                return f.read()
        elif detached_signature is not None:
            # gpgv 2.2.4-1ubuntu1 seems to have a bug (or difference from
            # documentation) in that using --output returns nothing in the case
            # of a detached signature. But if we have a detached signature, all
            # of the unverified data has been guaranteed to be verified when
            # gpgv returns an exit status of 0. We can therefore just return
            # the unverified data that we just verified.
            return unverified_data
        else:
            # gpg 2.1.15-1ubuntu8 seems to have a bug that --output does
            # nothing, including for clearsigned signatures. gpgv in the same
            # version has no defined --output option. In this case we have no
            # way of determining which part of the input file was verified,
            # since it may not all have been signed (before and after the text
            # markers for example). So we cannot treat anything as verified.
            # This bug is reported to have been fixed upstream in 2.1.16 and
            # --output added to gpgv there. This exception should not be raised
            # with a newer version of gpgv (at least 2.1.16 according to
            # upstream NEWS, and verified working in 2.2.4-1ubuntu1).
            raise RuntimeError(
                "gpgv did not return verified data in --output and so the "
                "verified part of the clearsigned data is not available"
            )


class Release:
    def __init__(self, suite_url, verified_release_data):
        """Not to be called directly. Use Release.from_base_url().

        :param str suite_url: the URL of the top level of the suite.
        :param bytes verified_release_data: the contents of the Release file,
            which must already have had its signature validated.
        """
        self.suite_url = suite_url
        self.deb822 = debian.deb822.Release(verified_release_data.splitlines())
        assert HASH in self.deb822
        self.files = {
            entry['name']: (entry[HASH], int(entry['size']))
            for entry in self.deb822[HASH]
        }

    @classmethod
    def from_base_url(cls, base_url, suite, trusted_keyring_paths=None):
        """Fetch Release file, validate it and instantiate a Release instance.

        :param str base_url: the top level of the apt repository. For example:
            'http://archive.ubuntu.com/ubuntu'
        :param str suite: the name of the suite. Examples: 'bionic',
            'trusty-proposed'.
        :param list(str) trusted_keyring_paths: filesystem paths to gpg
            keyrings to trust. If the data has been signed by a key in
            one of these keyrings and the signature is valid, the data
            is immediately treated as verified, regardless of key
            signatures or trust paths. Defaults to
            DEFAULT_TRUSTED_KEYRING_PATHS defined elsewhere in this
            module.
        :rtype Release
        :raises SignatureValidationError: if a repository is found with a bad
            signature.
        :raises RepositoryNotFound: if a (signed) repository cannot be found.
        """
        suite_url = "%s/dists/%s" % (base_url, suite)
        in_release_url = "%s/InRelease" % suite_url
        release_url = "%s/Release" % suite_url
        release_sig_url = "%s/Release.gpg" % suite_url

        unverified_release_data = _maybe_fetch_release_url(in_release_url)
        if unverified_release_data is None:
            unverified_release_data = _maybe_fetch_release_url(release_url)
            if unverified_release_data is None:
                raise RepositoryNotFoundError(
                    "Release file not found at %s" % release_url,
                )
            release_data_sig = _maybe_fetch_release_url(release_sig_url)
            if release_data_sig is None:
                raise RepositoryNotFoundError(
                    "Release file sig not found at %s" % release_sig_url,
                )
            verified_release_data = _verify(
                unverified_release_data,
                release_data_sig,
                trusted_keyring_paths=trusted_keyring_paths,
            )
        else:
            verified_release_data = _verify(
                unverified_release_data,
                trusted_keyring_paths=trusted_keyring_paths,
            )

        return cls(suite_url, verified_release_data)

    @property
    def by_hash(self):
        """Whether or not by-hash is available on this suite.

        :rtype bool
        """
        return bool(self.deb822.get('Acquire-By-Hash', False))

    def _get_file_url(self, name):
        """Obtain full URL for a particular file

        :param str name: file name
        :rtype str
        """
        file_hash, file_size = self.files[name]
        if self.by_hash:
            # Contents files live at URLs like
            # http://archive.ubuntu.com/ubuntu/dists/bionic/by-hash/SHA256/
            # and are requested with name='Contents-amd64.gz'
            # Sources files live at URLs like
            # http://archive.ubuntu.com/ubuntu/dists/bionic/main/source/by-hash/SHA256/
            # and are requested with name='main/source/Sources.gz'
            # so we want to extract the dirname of name
            name_head, name_tail = os.path.split(name)
            url_parts = [self.suite_url, name_head, 'by-hash', HASH, file_hash]
        else:
            url_parts = [self.suite_url, name]
        # skip empty parts, e.g. name_head above
        url = '/'.join(x for x in url_parts if x)
        return url

    def get_file_bytes(self, name):
        file_hash, file_size = self.files[name]
        url = self._get_file_url(name)

        # Do not read more than the expected file size to prevent a memory DoS
        data = urllib.request.urlopen(url).read(file_size)
        if HASH_FUNC(data) != file_hash:
            raise HashVerificationError()
        return data

    def has_file(self, name):
        return name in self.files
