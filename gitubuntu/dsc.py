import logging
import os
import re
import sys
try:
    pkg = 'python3-ubuntutools'
    from ubuntutools.archive import Dsc
except ImportError:
    logging.error('Is %s installed?', pkg)
    sys.exit(1)

orig_re = re.compile(r'.*\.orig(-[^.]+)?\.tar\.[^.]+$')

class GitUbuntuDsc(Dsc):
    def __init__(self, dsc_path):
        self._dsc_path = dsc_path
        self._dsc_dir = os.path.dirname(os.path.abspath(dsc_path))
        self._orig = None
        with open(self._dsc_path) as dscf:
            super(GitUbuntuDsc, self).__init__(dscf)

    # adapted from ubuntutools.archive.SourcePackage.verify
    def verify(self):
        return all(self.verify_file(os.path.join(self.dsc_dir,
                                                 entry['name']))
                   for entry in self['Files'])

    @property
    def dsc_path(self):
        return self._dsc_path

    @property
    def dsc_dir(self):
        return self._dsc_dir

    @property
    def orig_tarball_path(self):
        if self._orig:
            return self._orig
        orig = None
        for entry in self['Files']:
            if orig_re.match(entry['name']):
                orig = os.path.join(self.dsc_dir,
                                    entry['name'])
                logging.debug('Verifying orig tarball %s' % orig)
                if not self.verify_file(orig):
                    return None
                break
        self._orig = orig
        return self._orig
