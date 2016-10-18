#!/usr/bin/env python3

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
from usd.GitRepository import USDGitRepository
from usd.SourceInformation import USDSourceInformation, NoPublicationHistoryException
try:
    pkg = 'python3-debian'
    import debian
    pkg = 'python3-pkg-resources'
    import pkg_resources
except ImportError:
    logging.error('Is %s installed?', pkg)
    sys.exit(1)

def parse_args():
    parser = argparse.ArgumentParser(
        description='Update a launchpad git tree based upon the state of the '
                    'Ubuntu and Debian archives',
        formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument('package', type=str,
                        help='Which package to update in the git tree')
    parser.add_argument('-o', '--lp-owner', type=str,
                        help='Which launchpad user\'s tree to update',
                        default='ubuntu-server-dev')
    parser.add_argument('-l', '--lp-user', type=str,
                        help='Specify the Launchpad user to use',
                        default=getpass.getuser())
    parser.add_argument('--no-push', action='store_true',
                        help='Do not push to the remote')
    parser.add_argument('--no-clean', action='store_true',
                        help='Do not clean the temporary directory')
    parser.add_argument('-v', '--verbose', action='store_true',
                        help='Increase verbosity')
    parser.add_argument('-d', '--directory', type=str,
                        help='Use git repository at specified location rather '
                             'than a temporary directory (implies --no-clean). '
                             'Will create the local repository if needed.')
    parser.add_argument('-P', '--parentfile', type=str,
                        help='File specifying parent-child relationship '
                             'overrides as: '
                             '<pkgname> <child version> <parent1 version> <parent2 version> '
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
    return parser.parse_args()

def srcpkg_version_compare(x, y):
    return debian.debian_support.version_compare(x.source_package_version, y.source_package_version)

def cleanup(no_clean, local_dir):
    if not no_clean:
        shutil.rmtree(local_dir)
    else:
        print('Leaving %s as directed' % local_dir)

def parse_parentfile(pkgname, parentfile):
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

def parse_patchfile(pkgname, patchfile):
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

def main():
    args = parse_args()
    pkgname = args.package
    owner = args.lp_owner
    user = args.lp_user
    no_clean = args.no_clean
    if args.directory is not None:
        no_clean = True
    no_push = args.no_push

    if args.verbose:
        logging.basicConfig(level=logging.DEBUG)

    parent_overrides = parse_parentfile(pkgname,
                                        os.path.abspath(args.parentfile)
                                       )
    patch_overrides = parse_patchfile(pkgname,
                                      os.path.abspath(args.patchfile)
                                     )

    remote_url = ('git.launchpad.net/~%s/ubuntu/+source/%s' %
                  (owner, pkgname))

    local_repo = USDGitRepository(pkgname,
                                  args.directory,
                                  remote_url,
                                  owner,
                                  user)

    atexit.register(cleanup, no_clean, local_repo.local_dir)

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

    history_found = []
    for distname, versions, dist_sinfo in (
            ("debian", debian_head_versions, debian_source_information),
            ("ubuntu", ubuntu_head_versions, ubuntu_source_information)):
        try:
            for srcpkg_information in \
                    dist_sinfo.launchpad_versions_published_after(versions):
                local_repo.import_spi(srcpkg_information, parent_overrides,
                                      [x for x in patch_overrides if x['distribution'] == distname]
                                     )
            history_found.append(distname)
        except NoPublicationHistoryException:
            logging.warning("No publication history found for %s in %s. ",
                            pkgname, distname)

    if len(history_found) == 0:
        logging.error("No publication history for '%s' in debian or ubuntu."
                      "  Wrong source package name?", pkgname)
        sys.exit(1)

    devel_series = ubuntu_source_information.current_series_name
    devel_head = local_repo.get_importer_head('ubuntu/%s-proposed' % devel_series)
    if devel_head is None:
        devel_head = local_repo.get_importer_head('ubuntu/%s' % devel_series)
    local_repo.update_importer_head_to_commit("ubuntu/devel",
                                     str(devel_head.peel().id))

    os.chdir(oldcwd)

    local_repo.garbage_collect()

    if no_push:
        print('Not pushing to remote as specified')
    else:
        local_repo.push(remote_url, user)
