# Requirements from Barcelon sprint with Ubuntu Server Team:
# Run with "importer-command <package>"
# Needs access to:
# 	Launchpad git push to ~ubuntu-server-dev.
#	Local git cache (maybe optional for a prototype).
# Must be idempotent.
# Must pick up any (zero or more) intermediate uploads since the previous
# import. Use Launchpad publishing history perhaps?
# Import new Debian versions automatically
#	Verification: second changelog entry must match version tag in debian
#	tracking branch.
# Import new Ubuntu versions automatically
#	Verification: second changelog entry must match version tag in current
#	Ubuntu tracking branch, OR match a newer parent version tag in debian
#	tracking branch.
#	Import will use the verified parent as the parent commit.
# If verification fails, then import anyway, but log and use an orphan commit.
#
# Results in a set of branches (git heads):
#    - One per distribution/series/pocket
#      + note in LP web UI that series is called target
#    - For a given import, the parent(s) of that commit are:
#       + the previous published version in distribution/series/pocket
#       + the last imported version from debian/changelog

import argparse
import atexit
import getpass
import logging
import os
import re
import shutil
import sys
import tempfile
from usd.cache import CACHE_PATH
from usd.git_repository import USDGitRepository
from usd.source_information import USDSourceInformation, NoPublicationHistoryException
from usd.version import VERSION
try:
    pkg = 'python3-debian'
    import debian
    pkg = 'python3-pkg-resources'
    import pkg_resources
except ImportError:
    logging.error('Is %s installed?', pkg)
    sys.exit(1)

class USDImport:
    def __init__(self):
        pass

    def parse_args(self, subparsers=None):
        kwargs = dict(description='Update a launchpad git tree based upon '
                                  'the state of the Ubuntu and Debian archives',
                      formatter_class=argparse.ArgumentDefaultsHelpFormatter
                     )
        if subparsers:
            parser = subparsers.add_parser('import', **kwargs)
            subparsers.help += '\nimport - %s' % kwargs['description']
            parser.set_defaults(func=self.main)
        else:
            parser = argparse.ArgumentParser(**kwargs)
        parser.add_argument('package', type=str,
                            help='Which package to update in the git tree')
        parser.add_argument('-o', '--lp-owner', type=str,
                            help='Which launchpad user\'s tree to update',
                            default='ubuntu-server-dev')
        parser.add_argument('-l', '--lp-user', type=str,
                            help='Specify the Launchpad user to use',
                            default=getpass.getuser())
        parser.add_argument('--dl-cache', type=str,
                            help=('Cache directory for downloads. Default is to '
                                  'put downloads in <directory>/.git/%s' %
                                  CACHE_PATH
                                 ),
                            default=argparse.SUPPRESS)
        parser.add_argument('--no-push', action='store_true',
                            help='Do not push to the remote')
        parser.add_argument('--no-clean', action='store_true',
                            help='Do not clean the temporary directory')
        parser.add_argument('-v', '--verbose', action='store_true',
                            help='Increase verbosity')
        parser.add_argument('-d', '--directory', type=str,
                            help='Use git repository at specified location rather '
                                 'than a temporary directory (implies --no-clean). '
                                 'Will create the local repository if needed.',
                            default=argparse.SUPPRESS
                           )
        parser.add_argument('-P', '--parentfile', type=str,
                            help='File specifying parent-child relationship '
                                 'overrides as: '
                                 '<pkgname> <child version> <publish parent version> <changelog parent version> '
                                 'with one override per line. If not specified, '
                                 'will search for a file named parent_overrides.txt '
                                 'in the script\'s package.',
                                 default=pkg_resources.resource_filename(
                                     'usd',
                                     'parent_overrides.txt'
                                                                        )
                           )
        parser.add_argument('-T', '--patchfile', type=str,
                            help='File specifying patch(es) to apply to '
                                 'certain versions to fix parse errors: '
                                 '<distribution>/<pkgname> <inclusive start version> <exclusive end version> <path to patch> '
                                 'with one patch per line. \'-\' indicates '
                                 'no limit. If not specified, '
                                 'will search for a file named patch_overrides.txt '
                                 'in the script\'s package.',
                                 default=pkg_resources.resource_filename(
                                     'usd',
                                     'patch_overrides.txt'
                                                                        )
                           )
        parser.add_argument('-L', '--pullfile', type=str,
                            help='File specifying source files to use '
                                 'instead of Launchpad, to work around '
                                 'source file shadowing: '
                                 '<pkgname> <version> <URL of DSC file> <URLs of orig files>'
                                 'with one package per line. \'-\' for the '
                                 'DSC file indicates to use the one from '
                                 'Launchpad. If not specified, '
                                 'will search for a file named pull_overrides.txt '
                                 'in the script\'s package.',
                                 default=pkg_resources.resource_filename(
                                     'usd',
                                     'pull_overrides.txt'
                                                                        )
                           )
        parser.add_argument('--retries', type=int,
                            help='Number of times to attempt to retry '
                                 'downloading from Launchpad.',
                            default=3
                           )
        parser.add_argument('--retry-backoffs',
                            type=lambda s : [int(item) for item in s.split(',')],
                            help='Comma-separated list of backoffs in '
                                 'seconds to use between each retry '
                                 'attempt. Default is exponential backoff.',
                            default=argparse.SUPPRESS
                           )
        if not subparsers:
            return parser.parse_args()

    def cleanup(self, no_clean, local_dir):
        """Recursively remove local_dir if no_clean is not True"""
        if not no_clean:
            shutil.rmtree(local_dir)
        else:
            print('Leaving %s as directed' % local_dir)

    def parse_parentfile(self, pkgname, parentfile):
        """Extract parent overrides from a file

        The parent overrides file specifies parent-child relationship(s),
        where the importer may not be able to determine them automatically.
        The format of the file is:
        <pkgname> <child version> <publish parent version> <changelog parent version>
        with one override per line.

        <pkgname> is the name of the source package to which this override
        applies.

        <child version> is the published version to which this override
        applies.

        The <publish parent version> is the prior version published in the
        same series/pocket, or the immediately preceding series/pocket, if
        this is the first publish in a series/pocket.

        The <changelog parent version> is the prior version in the
        child publish's debian/changelog.

        Keyword Arguments:
        pkgname -- Name of package to search for
        parentfile -- Path to parent overrides file
        """
        parent_overrides = dict()
        try:
            with open(parentfile) as f:
                for line in f:
                    if line.startswith('#'):
                        continue
                    m = re.match(
                        r'(?P<pkgname>\S*)\s*(?P<childversion>\S*)\s*(?P<parent1version>\S*)\s*(?P<parent2version>\S*)',
                        line
                        )
                    if m is None:
                        continue
                    if m.group('pkgname') != pkgname:
                        continue
                    parent_overrides[m.group('childversion')] = {
                        'publish_parent':m.group('parent1version'),
                        'changelog_parent':m.group('parent2version')
                        }
        except FileNotFoundError:
            pass
        return parent_overrides

    def parse_patchfile(self, pkgname, patchfile):
        """Extract source patches from a file

        The patch overrides file specifies source patches that are needed to
        make a range of publishes importable. Typically, this might be
        because a historical debian/changelog is not parseable by
        dpkg-parsechangelog, but other cases may exist.

        The format of the patch overrides file is:
        <distribution>/<pkgname> <inclusive start version> <exclusive end version> <path to patch>
        with one patch per line.

        <distribution> is either 'debian' or 'ubuntu' as appropriate. The
        separation of distributions is necessary because Ubuntu-specific
        source patches may be needed for a range of publishes, but Debian
        published versions may be in that range that do not need the patch.

        <pkgname> is the name of the source package to which this source
        patch applies.

        <inclusive start version> is the first published version which needs
        this patch, inclusive of that version. '-' indicates the first
        published version in Launchpad for this source package needs this
        patch.

        <exclusive end version> is the next published version which does
        not need this patch. '-' indicates that the current published
        versions need the patch.

        <path to patch> is a path to a patch which will apply to the
        extracted source package. The resulting tree should be importable by
        the importer.

        Keyword Arguments:
        pkgname -- Name of package to search for
        patchfile -- Path to patch overrides file
        """
        patch_overrides = list()
        try:
            with open(patchfile) as f:
                for line in f:
                    if line.startswith('#'):
                        continue
                    m = re.match(
                        r'(?P<distribution>\S*)/(?P<pkgname>\S*)\s*(?P<startversion>\S*)\s*(?P<endversion>\S*)\s*(?P<patch>\S*)',
                        line
                        )
                    if m is None:
                        continue
                    if m.group('pkgname') != pkgname:
                        continue
                    patch = m.group('patch')
                    patchpath = patch
                    if not os.path.isfile(patch):
                        patchpath = os.path.join(os.path.dirname(patchfile), patch)
                    patch_overrides.append({
                        'distribution':m.group('distribution'),
                        'start_version':m.group('startversion'),
                        'end_version':m.group('endversion'),
                        'patch':m.group('patch'),
                        'patchpath':patchpath
                        })
        except FileNotFoundError:
            pass
        return patch_overrides

    def parse_pullfile(self, pkgname, pullfile):
        """Extract source file overrides from a file

        The pull overrides file specifies sources to use for a source
        package instead of Launchpad, so that a publish is importable.
        Typically, this is needed when an orig tarball is republished with
        different contents than before, but with the same name, e.g., when
        an epoch bump occurs but the version is not changed. This is no
        longer typical, but can be seen historically.

        The format of the pull overrides file is:
        <pkgname> <version> <URL of dsc file> <URLs of orig files>
        with one package per line.

        <pkgname> is the name of the source package to which this override
        applies.

        <version> is the published version which needs
        this override.

        <URL of dsc file> is a URL to a valid DSC file for this publication.
        '-' indicates to use the DSC file from Launchpad.

        <URLs of orig files> is a whitespace-separated list of further URLs
        to download that are shadowed in Launchpad.

        Keyword Arguments:
        pkgname -- Name of package to search for
        pullfile -- Path to patch overrides file
        """
        pull_overrides = dict()
        try:
            with open(pullfile) as f:
                for line in f:
                    if line.startswith('#'):
                        continue
                    m = re.match(
                        r'(?P<pkgname>\S*)\s*(?P<version>\S*)\s*(?P<dscurl>\S*)\s*(?P<files>.*)',
                        line
                        )
                    if m is None:
                        continue
                    if m.group('pkgname') != pkgname:
                        continue
                    if m.group('dscurl') == '-':
                        # use DSC file from LP
                        dscurl = None
                    else:
                        dscurl = m.group('dscurl')
                    files = m.group('files').split()
                    pull_overrides[m.group('version')] = {
                        'dsc':dscurl,
                        'files':files
                        }
        except FileNotFoundError:
            pass
        return pull_overrides

    def main(self, args=None):
        args = args or self.parse_args()
        pkgname = args.package
        owner = args.lp_owner
        user = args.lp_user
        no_clean = args.no_clean
        try:
            directory = args.directory
            no_clean = True
        except AttributeError:
            directory = None
        no_push = args.no_push
        try:
            dl_cache = args.dl_cache
        except AttributeError:
            dl_cache = None
        retries = args.retries
        try:
            retry_backoffs = args.retry_backoffs
            if len(retry_backoffs) != retries:
                logging.error('Number of backoffs specified in '
                              '--retry-backoffs must match --retries.'
                             )
                sys.exit(1)
        except AttributeError:
            retry_backoffs = [2 ** i for i in range(retries)]

        # push to a parent class
        if args.verbose:
            logging.basicConfig(level=logging.DEBUG,
                                format='%(asctime)s - %(levelname)s:%(message)s',
                                datefmt='%m/%d/%Y %H:%M:%S',
                               )
        else:
            logging.basicConfig(format='%(asctime)s - %(levelname)s:%(message)s',
                                datefmt='%m/%d/%Y %H:%M:%S',
                               )

        logging.info('Ubuntu Server Team importer v%s' % VERSION)

        parent_overrides = self.parse_parentfile(pkgname,
                                                 os.path.abspath(args.parentfile)
                                                )
        patch_overrides = self.parse_patchfile(pkgname,
                                               os.path.abspath(args.patchfile)
                                              )
        pull_overrides = self.parse_pullfile(pkgname,
                                             os.path.abspath(args.pullfile)
                                            )

        local_repo = USDGitRepository(directory)
        local_repo.ensure_importer_branches_exist()

        atexit.register(cleanup, no_clean, local_repo.local_dir)

        remote_url = ('git.launchpad.net/~%s/ubuntu/+source/%s' %
                      (owner, pkgname))
        local_repo.add_and_fetch_remote('git://%s' % remote_url, 'importer')

        debian_source_information = USDSourceInformation('debian', pkgname)
        ubuntu_source_information = USDSourceInformation('ubuntu', pkgname)

        debian_head_versions = local_repo.get_imported_heads_and_versions('debian')
        for head_name in sorted(debian_head_versions):
            _, _, pretty_head_name = head_name.partition('importer/')
            logging.info('Last imported %s version is %s',
                pretty_head_name,
                debian_head_versions[head_name]['version']
                )

        ubuntu_head_versions = local_repo.get_imported_heads_and_versions('ubuntu')
        for head_name in sorted(ubuntu_head_versions):
            _, _, pretty_head_name = head_name.partition('importer/')
            logging.info('Last imported %s version is %s',
                pretty_head_name,
                ubuntu_head_versions[head_name]['version']
                )

        oldcwd = os.getcwd()
        os.chdir(local_repo.local_dir)

        if dl_cache is None:
            workdir = os.path.join(local_repo.git_dir, CACHE_PATH)
        else:
            workdir = dl_cache

        os.makedirs(workdir, exist_ok=True)

        history_found = []
        for distname, versions, dist_sinfo in (
                ("debian", debian_head_versions, debian_source_information),
                ("ubuntu", ubuntu_head_versions, ubuntu_source_information)):
            try:
                for srcpkg_information in \
                        dist_sinfo.launchpad_versions_published_after(versions,
                                                                      pull_overrides,
                                                                      workdir=workdir):
                    local_repo.import_spi(srcpkg_information, parent_overrides,
                                          [x for x in patch_overrides if x['distribution'] == distname],
                                          retries,
                                          retry_backoffs
                                         )
                history_found.append(distname)
            except NoPublicationHistoryException:
                logging.warning("No publication history found for %s in %s. ",
                                pkgname, distname)

        if len(history_found) == 0:
            logging.error("No publication history for '%s' in debian or ubuntu."
                          "  Wrong source package name?", pkgname)
            sys.exit(1)

        devel_hash = None
        devel_name = None
        for rel in ubuntu_source_information.series_list:
            for suff in ("-proposed", ""):
                devel_name = "importer/ubuntu/%s%s" % (rel, suff)
                p = local_repo.get_head_by_name(devel_name)
                if p:
                    devel_hash = p.peel().id
                    break
            if devel_hash:
                break

        if devel_hash is None:
            logging.warn("Package '%s' does not appear to have been published "
                         "in Ubuntu.  No importer/ubuntu/devel branch created.",
                         pkgname)
        else:
            logging.debug("Setting importer/ubuntu/devel branch to '%s' (%s)",
                          devel_name, devel_hash)
            local_repo.update_head_to_commit("importer/ubuntu/devel", devel_hash)

        os.chdir(oldcwd)

        local_repo.garbage_collect()

        if no_push:
            print('Not pushing to remote as specified')
        else:
            local_repo.push('%s@%s' % (user, remote_url))
