from setuptools import setup
from gitubuntu.version import VERSION

setup(name='gitubuntu',
      version=VERSION,
      packages=['gitubuntu'],
      entry_points={
          'console_scripts': [
              'git-ubuntu = gitubuntu.__main__:main'
                             ]
                   }
     )
