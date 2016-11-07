from setuptools import setup
from usd.version import VERSION

setup(name='usd',
      version=VERSION,
      packages=['usd'],
      entry_points={
          'console_scripts': [
              'usd = usd.__main__:main'
                             ]
                   }
     )
