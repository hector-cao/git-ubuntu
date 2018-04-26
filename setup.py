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
    install_requires=[
        'argcomplete==1.8.1',
        'python-debian==0.1.31',
        'pygit2==0.24.2',
        'launchpadlib==1.10.6',
        'petname',
        'setuptools',
        'keyrings.alt==2.2',
        'lazr.restfulclient==0.13.5',
        'pytest==3.1.3',
        'pytest-cov==2.5.1',
    ]
)
