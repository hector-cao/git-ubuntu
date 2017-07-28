import copy
import logging
import re
import sys
from gitubuntu.source_information import GitUbuntuSourceInformation

try:
    pkg = 'python3-pytest'
    import pytest
    pkg = 'python3-debian'
    import debian
    # This effectively declares an interface for the type of Version
    # object we want to use in the git-ubuntu code
    from debian.debian_support import NativeVersion as Version
except ImportError:
    logging.error('Is %s installed?', pkg)
    sys.exit(1)

__all__ = [
   "next_development_version",
   "next_sru_version",
   "version_compare",
]

def _decompose_version_string(version_string):
    """Return the "Ubuntu"-relevant parts of a version string

    Returns a 3-tuple of (prefix_parts, ubuntu_maj, ubuntu_min), throwing away
    some information.

    prefix_parts is a list of separated string parts forming the first
    "non-Ubuntu" part of the string, to which Ubuntu-specific version parts
    might be appended. This excludes any "build" and subsequent parts, as they
    are not relevant to version bumping. This also excludes any "ubuntu" and
    subseqent parts, as the necessary information there is encoded using
    ubuntu_maj and ubuntu_min instead.

    ubuntu_maj is the "major" Ubuntu version number as an integer, or None if
    not present. For example, in the version strings "1.0-2ubuntu3" and
    "1.0-2ubuntu3.4", 3 is the major Ubuntu version number in both cases. In
    "1.0-2", the major Ubuntu version number is not present.

    ubuntu_min is the "minor" Ubuntu version number as an integer, or None if
    not present. For example, in the version strings "1.0-2ubuntu3.4", 4 is the
    Ubuntu minor version number. In both "1.0-2" and "1.0-2ubuntu3", the minor
    Ubuntu version number is not present.

    For version strings not following these standard forms, the result is
    undefined except where specific test cases exist for them.
    """

    parts = [
        part
        for part in
        Version.re_all_digits_or_not.findall(version_string)
    ]

    if 'build' in parts and 'ubuntu' in parts:
        raise ValueError("Not sure how to decompose %s" % version_string)
    elif 'build' in parts:
        return parts[:parts.index('build')], None, None
    elif 'ubuntu' in parts:
        ubuntu_idx = parts.index('ubuntu')
        static_parts = parts[:ubuntu_idx]
        suffix_parts = parts[ubuntu_idx+1:]
        try:
            ubuntu_maj = int(suffix_parts[0])
        except IndexError:
            # nothing after "Xubuntu", treated as 1
            ubuntu_maj = 1
        if len(suffix_parts) < 2:
            ubuntu_min = None
        else:
            try:
                ubuntu_min = int(suffix_parts[-1])
            except ValueError:
                ubuntu_min = None
        return static_parts, ubuntu_maj, ubuntu_min
    else:
        return parts, None, None


def _bump_version_object(old_version_object, bump_function):
    """Return a new Version object with the correct attribute bumped

    Native packages need to have their debian_version bumped; conversely
    non-native packages need to have their upstream_version bumped with their
    debian_version staying the same. The bumping mechanism is the same either
    way. This function handles this by working out which is needed, calling
    bump_function with the old version string to return a bumped attribute
    string, and creating a new Version object with the required attributed
    bumped accordingly.
    """

    if old_version_object.debian_version is None:
        bump_attr = 'upstream_version'
    else:
        bump_attr = 'debian_version'

    old_version_string = getattr(old_version_object, bump_attr)
    new_version_string = bump_function(old_version_string)
    new_version_object = copy.deepcopy(old_version_object)
    setattr(new_version_object, bump_attr, new_version_string)
    return new_version_object


def _bump_development_version_suffix_string(version_suffix_string):
    """Return the next development version suffix

    Keeping the static parts the same, bump the Ubuntu major version
    (see _decompose_version_string for definitions of these terms) and
    drop any minors.
    """
    static_parts, old_ubuntu_maj, _ = _decompose_version_string(
        version_suffix_string
    )

    new_ubuntu_maj = 1 if old_ubuntu_maj is None else old_ubuntu_maj + 1
    new_suffix_parts = static_parts + ['ubuntu', str(new_ubuntu_maj)]

    return ''.join(new_suffix_parts)


def _bump_sru_version_suffix_string(version_suffix_string, series_string=None):
    """Return the next SRU version suffix

    Keeping the static parts the same, maintain the same major (or set
    it to 0 if the first major) and bump the minor. Keep the series
    string (e.g., 16.04) in the version, if it was present before.
    """
    static_parts, old_maj, old_min = _decompose_version_string(
        version_suffix_string
    )

    new_maj = 0 if old_maj is None else old_maj
    new_min = 1 if old_min is None else old_min + 1

    bumped_parts = ['ubuntu', str(new_maj), '.']
    if series_string:
        bumped_parts.extend([series_string, '.'])
    bumped_parts.append(str(new_min))

    return ''.join(static_parts + bumped_parts)


def next_development_version(version_string):
    """Return the next development version relative to @version_string
    """
    return _bump_version_object(
        Version(version_string),
        _bump_development_version_suffix_string
    )


def _next_sru_version(befores, series, current, afters):
    """Return the next SRU version respecting other series information

    Currently incorrect, as it does not actually use other series
    information.
    """
    return _bump_version_object(current, _bump_sru_version_suffix_string)


def max_version(lp_series_object, pkgname):
    """Return the latest published version for a given source package
    and series
    """
    ubuntu_source_information = GitUbuntuSourceInformation('ubuntu', pkgname)
    for spi in ubuntu_source_information.launchpad_versions_published(
        sorted_by_version=True, series=lp_series_object
    ):
        return Version(spi.version)


def next_sru_version(lp_series_object, pkgname):
    """Return the next SRU version for a given source package and series

    Queries Launchpad for publishing information about other active
    series for the same source package.
    """
    # for a series extract the required parameters
    ubuntu_source_information = GitUbuntuSourceInformation('ubuntu')
    active_series_objects = ubuntu_source_information.active_series
    befores = [max_version(before_series_object, pkgname)
        for before_series_object in active_series_objects
        if float(before_series_object.version) < float(lp_series_object.version)
    ]
    afters = [max_version(after_series_object, pkgname)
        for after_series_object in active_series_objects
        if float(after_series_object.version) > float(lp_series_object.version)
    ]
    current = max_version(lp_series_object, pkgname)
    return _next_sru_version(befores, lp_series_object, current, afters)


def version_compare(a, b):
    if a is None:
        if b is None:
            return 0
        return -1
    if b is None:
        return 1
    return debian.debian_support.version_compare(a, b)


@pytest.mark.parametrize('test_input, expected', [
    ('2', (['2'], None, None)),
    ('2ubuntu1', (['2'], 1, None)),
    ('2ubuntu1.3', (['2'], 1, 3)),
    ('2ubuntu0.16.04.3', (['2'], 0, 3)),
    ('2build1', (['2'], None, None)),
    ('2build1.3', (['2'], None, None)),
])
def test_decompose_version_string(test_input, expected):
    assert _decompose_version_string(test_input) == expected


@pytest.mark.parametrize('test_input, expected', [
    ('1.0-2', '1.0-2ubuntu1'),
    ('1.0-2ubuntu1', '1.0-2ubuntu2'),
    ('1.0-2ubuntu1.3', '1.0-2ubuntu2'),
    ('1.0-2ubuntu2', '1.0-2ubuntu3'),
    ('1.0-2build1', '1.0-2ubuntu1'),
    ('1', '1ubuntu1'),
    ('1ubuntu2', '1ubuntu3'),
    ('1.0-3ubuntu', '1.0-3ubuntu2'),
])
def test_next_development_version(test_input, expected):
    assert next_development_version(Version(test_input)) == expected


@pytest.mark.parametrize('befores, series, current, afters, expected', [
    ([], '16.04', '1.0-1', [], '1.0-1ubuntu0.1'),
    (['1.0-1'], '16.04', '1.0-1', [], '1.0-1ubuntu0.16.04.1'),
    ([], '16.04', '1.0-1', ['1.0-1'], '1.0-1ubuntu0.16.04.1'),
    (['1.0-1ubuntu1'], '16.04', '1.0-1ubuntu1', [], '1.0-1ubuntu1.16.04.1'),
    ([], '16.04', '1.0-1ubuntu1', ['1.0-1ubuntu1'], '1.0-1ubuntu1.16.04.1'),
    (['1.0-1ubuntu1'], '16.04', '1.0-1ubuntu1', ['1.0.1-ubuntu1'], '1.0-1ubuntu1.16.04.1'),
    (['1.0-1ubuntu1'], '16.04', '1.0-1ubuntu1', ['1.0.1-ubuntu2'], '1.0-1ubuntu1.16.04.1'),
    (['1.0-1ubuntu1.14.04.1'], '16.04', '1.0-1ubuntu1.16.04.1', ['1.0-1ubuntu1.17.10.1'], '1.0-1ubuntu1.16.04.2'),
    (['1.0-1ubuntu1.14.04.1'], '16.04', '1.0-1ubuntu1', ['1.0-1ubuntu2'], '1.0-1ubuntu1.16.04.1'),
    (['1.0-1ubuntu1.14.04.1'], '16.04', '1.0-1ubuntu1', ['1.0-1ubuntu1.17.10.1'], '1.0-1ubuntu1.16.04.1'),
    (['1.0-1'], '16.04', '1.0-1ubuntu1', ['1.0-1ubuntu11'], '1.0-1ubuntu1.1'),
    (['1.0-1'], '16.04', '1.0-2ubuntu1', ['1.0-2ubuntu11'], '1.0-2ubuntu1.1'),
    ([], '16.04', '1.0-2ubuntu1', ['2.0-2ubuntu1'], '1.0-2ubuntu1.1'),
])
def test_next_sru_version(befores, series, current, afters, expected):
    assert _next_sru_version(
        befores=[Version(vstr) for vstr in befores],
        series=series,
        current=Version(current),
        afters=[Version(vstr) for vstr in afters],
    ) == expected


@pytest.mark.parametrize('a, b, expected', [
    (None, '1.0-1', -1),
    (None, None, 0),
    ('1.0-1', None, 1),
    ('1.0-1', '1.0-1ubuntu1', -1),
    ('1.0-1ubuntu1', '1.0-1ubuntu1', 0),
    ('1.0-1ubuntu1', '2.0-1', -1),
    ('1.0-1ubuntu1', '1.0-2', -1),
])
def test_version_compare(a, b, expected):
    assert version_compare(a, b) == expected
