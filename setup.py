from setuptools import setup
from gitubuntu.version import VERSION

setup(name='gitubuntu',
      version=VERSION,
      packages=['gitubuntu'],
      entry_points={
          'console_scripts': [
              'gitubuntu = gitubuntu.__main__:main'
                             ]
                   }
     )
