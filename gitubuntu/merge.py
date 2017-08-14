import argparse
import logging
import os
from pygit2 import Commit
import shutil
import subprocess
import sys
import tempfile
import textwrap
from gitubuntu.git_repository import GitUbuntuRepository, git_dep14_tag
from gitubuntu.run import decode_binary, run
from gitubuntu.source_information import GitUbuntuSourceInformation
from gitubuntu.versioning import version_compare

class TagException(Exception):
    pass

class ReconstructException(Exception):
    pass

class GitUbuntuMerge:
    def __init__(self):
        pass

    def parse_args(self, subparsers=None, base_subparsers=None):
        kwargs = dict(description='Given a %(prog)s import\'d tree, assist with an Ubuntu merge',
                      formatter_class=argparse.RawTextHelpFormatter,
                      epilog='Creates old/ubuntu, old/debian and new/debian '
                             'tags for the specified Ubuntu merge.\n'
                             'Breaks the specified Ubuntu merge '
                             'into a sequence of non-git-merge-commits '
                             'suitable for rebasing.\n'
                             'Working tree must be clean.'
                     )
        if base_subparsers:
            kwargs['parents'] = base_subparsers
        if subparsers:
            parser = subparsers.add_parser('merge', **kwargs)
            parser.set_defaults(func=self.main)
        else:
            parser = argparse.ArgumentParser(**kwargs)

        parser.add_argument('subsubcommand',
                            help='start - Breakup Ubuntu delta into individual commits\n'
                                 'finish - Construct d/changelog suitable for uploading. '
                                 '`%(prog)s merge start` must have been run first.',
                            metavar='start|finish',
                            choices=['start', 'finish'])

        width, _ = shutil.get_terminal_size()
        subhelp_width = width - 30
        subhelp_text = '\n'.join(textwrap.wrap(
            'A reference to a commit whose corresponding ' +
            'version is to be merged.',
            subhelp_width
                                              )
                                )
        parser.add_argument('commitish',
                            type=str,
                            help=subhelp_text
                           )
        subhelp_text = '\n'.join(textwrap.wrap(
            'A reference to a commit whose corresponding ' +
            'version to prepare to merge with. If not ' +
            'specified, debian/sid is used. ' +
            'If <onto> does not already exist as a ' +
            'local branch, it will be created and track ' +
            'pkg/<onto>.',
            subhelp_width
                                              )
                                )
        parser.add_argument('onto',
                            help=subhelp_text,
                            type=str,
                            default='debian/sid',
                            nargs='?'
                           )
        parser.add_argument('--bug',
                            help='Launchpad bug to close with this merge.',
                            type=str)
        parser.add_argument('--release', type=str,
                            help='Ubuntu release to target with merge. If not '
                            'specified, the current development release from '
                            'Launchpad is used.')
        parser.add_argument('-d', '--directory', type=str,
                            help='Use git repository at specified location.',
                            default=os.path.abspath(os.getcwd())
                           )
        parser.add_argument('-f', '--force',
                            help='Overwrite existing tags and branches, where '
                                 'applicable.',
                            action='store_true'
                           )
        parser.add_argument('--tag-only',
                            help='When rebasing a previous merge, only '
                                 'tag old/ubuntu, old/debian and new/debian.',
                            action='store_true'
                           )
        if not subparsers:
            return parser.parse_args()
        return 'merge - %s' % kwargs['description']

    def do_tag(self):
        errors = False
        prefix = ''
        try:
            self.local_repo.tag('%sold/ubuntu' % self.tag_prefix,
                                self.commitish, self.force)
        except:
            errors = True
        try:
            self.local_repo.tag('%sold/debian' % self.tag_prefix,
                                self.merge_base_id, self.force)
        except:
            errors = True
        try:
            self.local_repo.tag('%snew/debian' % self.tag_prefix,
                                self.onto, self.force)
        except:
            errors = True
        if errors:
            raise TagException('Failed to tag commits.')

    def do_reconstruct(self):
        versions=()
        self.local_repo.checkout_commitish(self.merge_base_id)
        cp = self.local_repo.git_run(['rev-list', '--ancestry-path',
                                      '--reverse',
                                     '%s..%s' % (self.merge_base_id, self.commitish)
                                     ]
                                    )
        for commit in cp.stdout.split(b'\n'):
            commit = decode_binary(commit).strip()
            # empty newline
            if len(commit) == 0:
                continue
            obj = self.local_repo.get_commitish(commit)
            args = ['cherry-pick',
                    '--allow-empty', '--keep-redundant-commits',
                   ]
            if len(obj.peel(Commit).parents) > 1:
                args += ['-m', '2']
            args += [str(obj.id)]
            self.local_repo.git_run(args)
        try:
            cp = self.local_repo.git_run(['diff', '--exit-code',
                                          self.commitish
                                         ]
                                        )
        except:
            logging.error('Resulting cleaned-up commit is not '
                          'source-identical to %s' % self.commitish
                         )
            logging.error(decode_binary(cp.stdout))
            raise ReconstructException('Failed to reconstruct commit.')

        old_head_version, _ = self.local_repo.get_changelog_versions_from_treeish(
                                  self.commitish
                                                                      )
        self.local_repo.tag('%sreconstruct/%s' %
                             (self.tag_prefix, git_dep14_tag(old_head_version)),
                            str(self.local_repo.get_commitish('HEAD').id),
                            self.force
                           )

    def do_start(self):
        try:
            self.do_tag()
            if not self.tag_only:
                self.do_reconstruct()
        except (TagException, ReconstructException):
            sys.exit(1)

    def do_merge_changelogs(self):
        # save self.merge_base_id:debian/changelog to tmp file
        old_debian_changelog = self.local_repo.extract_file_from_treeish(
            self.merge_base_id, 'debian/changelog')
        old_ubuntu_changelog = self.local_repo.extract_file_from_treeish(
            self.commitish, 'debian/changelog')
        new_debian_changelog = self.local_repo.extract_file_from_treeish(
            self.onto, 'debian/changelog')
        run(['dpkg-mergechangelogs', old_debian_changelog.name,
             old_ubuntu_changelog.name, new_debian_changelog.name,
             'debian/changelog'])
        # handle conflicts
        self.local_repo.git_run(['commit', '-m', 'merge-changelogs',
                                 'debian/changelog'])
        old_debian_changelog.close()
        old_ubuntu_changelog.close()
        new_debian_changelog.close()

    def do_reconstruct_changelog(self):
        # XXX: extract release from launchpad, add flag
        distribution = self.release
        if not distribution:
	    # Don't need most arguments here as we're only grabbing some
	    # data from launchpad about the active series
            ubuntu_source_information = GitUbuntuSourceInformation('ubuntu',
                None)
            distribution = ubuntu_source_information.active_series_name_list[0]
        run(['dch', '--force-distribution', '--distribution',
             distribution, 'PLACEHOLDER'])
        with tempfile.NamedTemporaryFile(mode='w+t', delete=False) as fp:
            with open('debian/changelog', 'r+t') as dch:
                for line in dch:
                    if 'PLACEHOLDER' in line:
                        fp.write('  * Merge with Debian unstable')
                        if self.bug:
                            fp.write(' (LP: #%s)' % self.bug)
                        fp.write('. Remaining changes:\n')
                        # merge-changelogs is HEAD
                        cp = self.local_repo.git_run(['rev-list', '--reverse',
                                                      '%s..HEAD^' % self.onto])
                        for rev in decode_binary(cp.stdout).splitlines():
                            cp = self.local_repo.git_run(['log', '--pretty=%B',
                                                     '-n', '1', rev])
                            out = decode_binary(cp.stdout)
                            look_for_marker = False
                            if '--CL--' in out:
                                look_for_marker = True
                            # None implies changelog entry not yet seen
                            top_level_changelog = None
                            message = ''
                            for s in out.splitlines():
                                # Skip blanklines
                                if not s:
                                    continue
                                if look_for_marker:
                                    if '--CL--' in s:
                                        look_for_marker = False
                                else:
                                    if '--CL--' in s:
                                        break
                                    if top_level_changelog is None:
                                        top_level_changelog = False
                                        if s.strip().startswith('*'):
                                            top_level_changelog = True
                                    # Don't close old bugs, but close new bugs
                                    if top_level_changelog is False:
                                        s = s.replace('LP:', 'LP')
                                    message += s + '\n'
                            fp.write(message)
                    else:
                        fp.write(line)
                fp.flush()
                shutil.move(fp.name, dch.name)
                dch.flush()
        self.local_repo.git_run(['commit', '-m', 'reconstruct-changelog',
                                 'debian/changelog'])

    def do_update_maintainer(self):
        run(['update-maintainer'])
        paths = []
        for path in ['debian/control', 'debian/control.in']:
            if os.path.exists(path):
                paths.append(path)
        cmd = ['commit', '-m', 'update-maintainer']
        cmd.extend(paths)
        self.local_repo.git_run(cmd)

    def do_finish(self):
        # 0) check is either new/debian or lp#/new/debian is an ancestor
        # of HEAD
        ancestor_check = False
        ancestors_checked = set()
        # if --bug was not passed, merge-base will fail because it
        # can't find the bug-specific tag
        try:
            ancestors_checked.add('%snew/debian' % self.tag_prefix)
            self.local_repo.git_run(
                [
                    'merge-base',
                    '--is-ancestor',
                    '%snew/debian' % self.tag_prefix,
                    'HEAD',
                ],
                verbose_on_failure=False,
            )
            ancestor_check = True
        except subprocess.CalledProcessError as e:
            try:
                ancestors_checked.add('new/debian')
                self.local_repo.git_run(
                    ['merge-base', '--is-ancestor', 'new/debian', 'HEAD'],
                    verbose_on_failure=False,
                )
                ancestor_check = True
            except subprocess.CalledProcessError as e:
                pass

        if not ancestor_check:
            if len(ancestors_checked) > 1:
                msg = ' and '.join(ancestors_checked) + ' are not ancestors'
            else:
                msg = '%s is not an ancestor' % ancestors_checked.pop()
            if self.force:
                logging.error("%s of the HEAD commit, but --force passed.",
                    msg
                )
            else:
                logging.error("%s of the HEAD commit. Did you run "
                    "`git-ubuntu merge start` first? (Pass -f to force "
                    "the merge).", msg
                )
                sys.exit(1)

        # 1) git merge-changelogs old/ubuntu old/debian new/debian
        self.do_merge_changelogs()
        # 2) git reconstruct-changelog <onto>
        self.do_reconstruct_changelog()
        # TODO elide from each entry any lines outside of changelog-markers
        # (add flag to specify it?)
        # 3) update-maintainer
        self.do_update_maintainer()

    def main(self, args):
        self.local_repo = GitUbuntuRepository(args.directory)

        self.commitish = args.commitish
        self.onto = args.onto
        self.force = args.force
        self.tag_only = args.tag_only
        self.pullfile = args.pullfile
        self.bug = args.bug
        self.release = args.release

        self.tag_prefix = ''
        if self.bug:
            self.tag_prefix = 'lp%s/' % self.bug

        try:
            self.commitish_obj = self.local_repo.get_commitish(self.commitish)
        except KeyError:
            logging.error('%s is not a defined object in this git '
                          'repository.' % self.commitish
                         )
            sys.exit(1)

        commitish_version, _ = (
            self.local_repo.get_changelog_versions_from_treeish(
                str(self.commitish_obj.id),
            )
        )

        try:
            self.onto_obj = self.local_repo.get_commitish(self.onto)
            onto_version, _ = self.local_repo.get_changelog_versions_from_treeish(self.onto)
            if version_compare(commitish_version, onto_version) >= 0:
                if self.force:
                    logging.info('%s version (%s) is after %s version (%s), '
                                 'but --force passed.', self.commitish,
                                 commitish_version, self.onto, onto_version)
                else:
                    logging.error('%s version (%s) is after %s version (%s). '
                                  'Are you sure you want to merge? '
                                  '(Pass -f to force the merge).',
                                  self.commitish, commitish_version,
                                  self.onto, onto_version)
                    sys.exit(1)
        except KeyError:
            logging.info('%s is not a defined object in this '
                         'git repository.', self.onto)
            logging.info('Creating a local branch named %s '
                         'tracking pkg/%s.', self.onto, self.onto)
            try:
                branch = self.local_repo.create_tracking_branch(
                            self.onto,
                            'pkg/%s' % self.onto,
                            force=self.force)
            except:
                logging.error('Failed to create local branch (%s). '
                              'Does it already exist (pass -f)?' %
                              self.onto
                             )
                sys.exit(1)
            self.onto_obj = self.local_repo.get_commitish(self.onto)
 
        cp = run(['git', 'status', '--porcelain'])
        if len(cp.stdout) > 0:
            logging.error('Working tree must be clean to continue:')
            logging.error(decode_binary(cp.stdout))
            sys.exit(1)
 
        merge_base_id = self.local_repo.raw_repo.merge_base(
            self.onto_obj.id,
            self.commitish_obj.id
        )
        if merge_base_id is None:
            logging.error('Unable to find a common ancestor for '
                          '%s and %s.', self.onto, self.commitish)
            sys.exit(1)

        if merge_base_id == self.onto_obj.id:
            logging.error('The common ancestor of %s and %s is '
                          'identical to %s. No merge is necessary.',
                          self.onto, self.commitish, self.onto)
            sys.exit(1)

        self.merge_base_id = str(merge_base_id)
        merge_base_version, _ = self.local_repo.get_changelog_versions_from_treeish(self.merge_base_id)

        if args.subsubcommand == 'start':
            self.do_start()
        elif args.subsubcommand == 'finish':
            self.do_finish()
