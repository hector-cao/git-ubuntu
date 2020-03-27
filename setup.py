from setuptools import setup
from gitubuntu.version import VERSION

setup(name='gitubuntu',
    version=VERSION,
    packages=['gitubuntu'],
    entry_points={
        'console_scripts': [
            'git-ubuntu = gitubuntu.__main__:main'
        ],
    },
    include_package_data=True,
	url="https://code.launchpad.net/~usd-import-team/usd-importer/+git/usd-importer",
	maintainer="Ubuntu Server Team",
	maintainer_email="usd-import-team@lists.launchpad.net ",

    # Pinning notes
    #
    # See LP: #1855725 on unnecessary pins.
    #
    # pygit2: when >= 0.27.3, git_repository_test.py::pygit2_signature_tuple
    #     can be removed and callers adjusted. See the docstring in that
    #     function for details. When >= 0.27.2,
    #     git_repository.py::GitUbuntuRepository.descendant_of can be removed
    #     and callers adjusted. See the docstring in that function for details.

    install_requires=[
        'argcomplete==1.8.1',
        'astroid<2.3',  # https://github.com/PyCQA/pylint/issues/3137
        'cachetools',
        'python-debian==0.1.31',
        'pygit2==0.24.2',  # see pinning notes above
        'launchpadlib==1.10.6',
        'petname',
        'pylint<2.4',  # https://github.com/PyCQA/pylint/issues/3137#issuecomment-542286971
        'setuptools',
        'keyring>=16.0.1',  # https://github.com/jaraco/keyrings.alt/issues/28
        'keyrings.alt',
        'lazr.restfulclient',
        'pytest==3.1.3',
        'pytest-cov==2.5.1',
        'systemd-python',
    ]
)
