import argparse
import itertools
import logging
import os
from subprocess import CalledProcessError
import sys
import tempfile
import unittest.mock
from gitubuntu.git_repository import GitUbuntuRepository, git_dep14_tag
from gitubuntu.logging import warning, error, fatal
from gitubuntu.run import run, decode_binary
from gitubuntu.source_information import GitUbuntuSourceInformation
import gitubuntu.versioning

try:
    pkg = "python3-pygit2"
    import pygit2
    pkg = 'python3-pytest'
    import pytest
    pkg = "python3-debian"
    import debian
except ImportError:
    logging.error("Is %s installed?", pkg)
    sys.exit(1)

class LintNamespaceError(Exception):
    pass

def _derive_lint_namespace(commitish_string, remote_names):
    '''return the expected namespace to find tags in given

    commitish_string is either 'HEAD' or is a ref-name

    If it is HEAD, the namespace is ''
    Else
        If commitish_string resembles a remote/* ref path, use
        remote/ as the namespace.
        Else, warn and use ''
    '''
    if commitish_string == 'HEAD':
        logging.warning("Detached HEAD, assuming no namespace for "
            "tags. Pass --lint-namespace if this is incorrect."
        )
        return ''
    for r in remote_names:
        if commitish_string.startswith(r):
            return r + '/'
    else:
        logging.warning("Not linting a remote-tracking branch, "
            "assuming no namespace for branches and tags. Pass "
            "--lint-namespace if this is incorrect."
        )
        return ''

@pytest.mark.parametrize('commitish_string, remote_names, expected', [
    ('HEAD', ['remoteA',], ''),
    ('my-branch', ['remoteA', 'remoteB'], ''),
    ('remoteA/my-branch', ['remoteA', 'remoteB'], 'remoteA/'),
    ('nsA/test1', ['remoteA', 'remoteB'], ''),
])
def test__derive_lint_namespace(commitish_string, remote_names, expected):
    assert _derive_lint_namespace(
        commitish_string,
        remote_names
    ) == expected

def _derive_target_branch_string(remote_branch_objects):
    '''Given a list of branch objects, return the name of the one to use as the target branch

    Returns either one of the branch objects' names, or the empty string
    to indicate no suitable candidate.
    '''
    if len(remote_branch_objects) == 0:
        logging.error("Unable to automatically determine importer "
            "branch: No candidate branches found."
        )
        return ''
    remote_branch_strings = [
        b.branch_name for b in remote_branch_objects
    ]
    if len(remote_branch_objects) > 1:
        # do the trees of each branch's tip match?
        if len(
            set(b.peel(pygit2.Tree).id for b in remote_branch_objects)
        ) != 1:
            logging.error("Unable to automatically determine importer "
                "branch: Multiple candidate branches found and "
                "their trees do not match: %s. This might be a "
                "bug in `git ubuntu lint`, please report it at "
                "https://bugs.launchpad.net/usd-importer. "
                "Please pass  --target-branch.",
                ", ".join(remote_branch_strings)
            )
            return ''
        # is ubuntu/devel one of the candidates?
        try:
            return [
                b for b in remote_branch_strings if 'ubuntu/devel' in b
            ].pop()
        except IndexError:
            pass
        # are all candidate branches for the same series?
        pkg_remote_branch_serieses = set(
            # remove the prefix, trim the distribution and
            # extract the series
            b[len('pkg/'):].split('/')[1].split('-')[0] for
            b in remote_branch_strings
        )
        if len(pkg_remote_branch_serieses) != 1:
            logging.error("Unable to automatically determine importer "
                "branch: Multiple candidate branches found and "
                "they do not target the same series: %s. Please pass "
                "--target-branch.", ", ".join(remote_branch_strings)
            )
            return ''
        # is a -devel branch present?
        if not any('-devel' in b for b in remote_branch_strings):
            logging.error("Unable to automatically determine importer "
                "branch: Multiple candidate branches found and "
                "none appear to be a -devel branch: %s. Please "
                "pass  --target-branch.", ", ".join(remote_branch_strings)
            )
            return ''
        # if so, favor -devel
        remote_branch_strings = [
            b for b in remote_branch_strings if '-devel' in b
        ]
    return remote_branch_strings.pop()

@pytest.mark.parametrize('same_remote_branch_names, different_remote_branch_names, expected', [
    ([], [], ''),
    (['pkg/ubuntu/xenial-devel',], [], 'pkg/ubuntu/xenial-devel'),
    (['pkg/ubuntu/xenial-security',], [], 'pkg/ubuntu/xenial-security'),
    (['pkg/ubuntu/xenial-updates', 'pkg/ubuntu/xenial-devel'], [],
        'pkg/ubuntu/xenial-devel'
    ),
    ([], ['pkg/ubuntu/xenial-updates', 'pkg/ubuntu/xenial-devel'],
        ''
    ),
    (['pkg/ubuntu/zesty-devel', 'pkg/ubuntu/zesty-proposed', 'pkg/ubuntu/devel'], [], 'pkg/ubuntu/devel'),
])
def test__derive_target_branch_string(same_remote_branch_names,
    different_remote_branch_names, expected
):
    remote_branch_objects = []
    for branch_name in same_remote_branch_names:
        b = unittest.mock.Mock()
        b.peel(pygit2.Tree).id = unittest.mock.sentinel.same_id
        b.branch_name = branch_name
        remote_branch_objects.append(b)
    for branch_name in different_remote_branch_names:
        b = unittest.mock.Mock()
        b.peel(pygit2.Tree).id = object() # need a different sentinel for each
        b.branch_name = branch_name
        remote_branch_objects.append(b)
    target_branch_string = _derive_target_branch_string(
        remote_branch_objects
    )
    assert target_branch_string == expected


_verbose = False
def success(msg, *args):
    if _verbose:
        print(msg % args)


def parse_args(subparsers=None, base_subparsers=None):
    kwargs = dict(
        description="Given a commitish, perform automated checks",
        formatter_class=argparse.RawTextHelpFormatter,
        epilog="An exit code of 0 indicates all checks passed",
    )
    if base_subparsers:
        kwargs["parents"] = base_subparsers
    if subparsers:
        parser = subparsers.add_parser("lint", **kwargs)
        parser.set_defaults(func=cli_main)
    else:
        parser = argparse.ArgumentParser(**kwargs)

    parser.add_argument("commitish",
        type=str,
        nargs="?",
        help="Commitish to lint",
    )
    parser.add_argument("--lint-namespace", type=str,
        help="The git-ref prefix under which the branches and tags "
             "to lint can be found. If linting a remote-tracking "
             "branch, this will be default to the remote name. If "
             "linting a local branch, this will default to ''."
    )
    parser.add_argument("--target-branch", type=str,
        help="Target branch (typically a remote-tracking branch in pkg/) "
             "the current branch is against. This will be derived if "
             "possible."
    )
    parser.add_argument("-d", "--directory", type=str,
        help="Use git repository at specified location.",
        default=os.path.abspath(os.getcwd())
    )
    if not subparsers:
        return parser.parse_args()
    return "lint - %s" % kwargs["description"]

def cli_main(args):
    repo = GitUbuntuRepository(args.directory)
    return do_lint(
        repo,
        args.commitish,
        args.lint_namespace,
        args.target_branch,
        args.verbose,
    )

def _check_commitish_exists(repo, commitish):
    try:
        actual_commitish_obj = repo.get_commitish(commitish)
        success("Verified %s exists", commitish)
        return True
    except KeyError:
        warning("%s not found", commitish)
        return False

def _check_commitish_exists_and_same(repo, expected_commitish_pretty_name,
    actual_commitish, expected_commitish, check_commit_id=False
):
    """Check @actual_commitish exists ad is the same tree as
    @expected_commitish

    Arguments:
    expected_commitish_pretty_name - a pretty name to print to refer to the
    expected value
    actual_commitish - commitish to check for
    expected_commitish - commitish to check against
    check_commit_id - if True, check the commit hashes match as well
    """
    ret = True
    if not _check_commitish_exists(repo, actual_commitish):
        return False

    try:
        expected_commitish_obj = repo.get_commitish(expected_commitish)
    except KeyError:
        fatal("Unable to find expected commit: %s", expected_commitish)

    actual_commitish_obj = repo.get_commitish(actual_commitish)
    if check_commit_id:
        expected_commit_id = str(expected_commitish_obj.id)
        actual_commit_id = str(actual_commitish_obj.id)
        if expected_commit_id == actual_commit_id:
            success("Verified %s is the same commit as %s",
                expected_commitish_pretty_name, actual_commitish
            )
        else:
            warning("Expected %s (%s) is not the same commit as %s (%s)",
                expected_commitish_pretty_name, expected_commit_id,
                actual_commitish, actual_commit_id
            )
            ret = False
    expected_commit_tree_id = str(
        expected_commitish_obj.peel(pygit2.Tree).id
    )
    actual_commit_tree_id = str(
        actual_commitish_obj.peel(pygit2.Tree).id
    )
    if expected_commit_tree_id == actual_commit_tree_id:
        success("Verified %s is the same tree as %s",
            expected_commitish_pretty_name, actual_commitish
        )
    else:
        error("Expected %s (%s) is not the same tree as %s (%s)",
            expected_commitish_pretty_name, expected_commit_tree_id,
            actual_commitish, actual_commit_tree_id
        )
        ret = False

    return ret

def print_hunk(hunk):
    for line in hunk.lines:
        print("%s%s" % (line.origin, line.content.rstrip()))

def print_patch(patch):
    for hunk in patch.hunks:
        print_hunk(hunk)

def _check_deconstruct_to_logical_patch(patch):
    if "debian/changelog" in patch.delta.new_file.path:
        success("Verified debian/changelog is in diff between "
            "deconstruct and logical"
        )
        return True
    if "debian/control" in patch.delta.new_file.path:
        ret = True
        for hunk in patch.hunks:
            _ret = True
            for line in hunk.lines:
                if line.origin == " ":
                    continue
                content = line.content.strip()
                if line.origin == "-":
                    if content.startswith("Maintainer:"):
                        continue
                if line.origin == "+":
                    if (
                        content.startswith("Maintainer:") and
                        content.endswith("<ubuntu-devel-discuss@lists.ubuntu.com>")
                    ):
                        continue
                    if content.startswith("XSBC-Original-Maintainer:"):
                        continue
                _ret = False
            if not _ret:
                error("unexpected differences between logical "
                    "and deconstruct tags"
                )
                print_hunk(hunk)
            ret = _ret and ret
        if ret:
            success("Verified only update-maintainer changes "
                "are in diff between deconstruct and logical to "
                "debian/control"
            )
        return ret
    error("Unexpected file changed between logical and deconstruct tags")
    print_patch(patch)
    return False


def get_changelog_blob(repo, commitish):
    tree = repo.get_commitish(commitish).peel(pygit2.Tree)
    debian_tree = repo.raw_repo[tree["debian"].id] # XXX: follow symlinks
    return repo.raw_repo[debian_tree["changelog"].id]

def get_control_blob(repo, commitish):
    tree = repo.get_commitish(commitish).peel(pygit2.Tree)
    debian_tree = repo.raw_repo[tree["debian"].id] # XXX: follow symlinks
    return repo.raw_repo[debian_tree["control"].id]

def _check_changelog_addition(repo, base_treeish, commitish):
    changelog_patch = repo.raw_repo.diff(
        get_changelog_blob(repo, base_treeish),
        get_changelog_blob(repo, commitish)
    )

    if not len(changelog_patch.hunks):
        error("No changelog entry added")
        return False
    elif len(changelog_patch.hunks) > 1:
        error("More than one changelog diff hunk detected")
        print_patch(changelog_patch)
        return False

    ret = True
    # The single hunk should consist of one or more new lines ("+") followed
    # by one or more context lines (" ") and nothing else
    line_types = [dl.origin for dl in changelog_patch.hunks[0].lines]
    if [k for k, g in itertools.groupby(line_types)] != ["+", " "]:
        error("Unexpected modifications to changelog detected")
        ret = False

    if changelog_patch.hunks[0].new_lines < 2:
        error("changelog must have added at least two lines")
        ret = False

    added_lines = [l.content for l in changelog_patch.hunks[0].lines if l.origin == "+"]
    if added_lines[-1] != "\n":
        error("last added line to changelog must be blank")
        ret = False

    changelog = debian.changelog.Changelog("".join(added_lines[:-1]),
        strict=True
    )
    if len(changelog.versions) != 1:
        error("must add exactly one changelog entry")
        ret = False

    if any(["\t" in l for l in added_lines]):
        warning("Tab characters found in new changelog entry")
        ret = False

    added_lines = [l.content for l in changelog_patch.hunks[0].lines if l.origin == "+"]
    if len(added_lines) == 0:
        error("No lines added to changelog")
        ret = False
    else:
        if added_lines[-1] != "\n":
            error("last added line to changelog must be blank")
            ret = False

        changelog = debian.changelog.Changelog("".join(added_lines[:-1]),
            strict=True
        )
        if len(changelog.versions) != 1:
            error("must add exactly one changelog entry")
            ret = False

        if any(["\t" in l for l in added_lines]):
            warning("Tab characters found in new changelog entry")
            ret = False

        if any([l.endswith(" \n") for l in added_lines]):
            warning("Trailing whitespace found in new changelog entry")
            ret = False

    if ret:
        success("Verified that only new modifications to changelog "
            "are top-most additions"
        )

    return ret

def hunks_identical(a, b):
    if a.old_start != b.old_start:
        return False
    if a.old_lines != b.old_lines:
        return False
    if a.new_start != b.new_start:
        return False
    if a.new_lines != b.new_lines:
        return False
    for (h_a, h_b) in zip(a.lines, b.lines):
        if h_a.origin != h_b.origin:
            return False
        if h_a.content != h_b.content:
            return False
        if h_a.old_lineno != h_b.old_lineno:
            return False
        if h_a.new_lineno != h_b.new_lineno:
            return False
        if h_a.num_lines != h_b.num_lines:
            return False
    return True

def hunk_in_patch(hunk, patch):
    for patch_hunk in patch.hunks:
        if (hunks_identical(patch_hunk, hunk)):
            return True
    return False

def tree_after_merge_changelogs(repo, old, new):
    if repo.raw_repo.head_is_detached:
        head_string = str(repo.raw_repo.head.resolve().peel().id)
    else:
        head_string = repo.raw_repo.head.name[len('refs/heads/'):]

    merge_base_id = str(
        repo.raw_repo.merge_base(
            repo.get_commitish(old).id,
            repo.get_commitish(new).id
        )
    )
    repo.checkout_commitish(new)
    changelog_files = []
    try:
        for tree in [merge_base_id, old, new]:
            changelog_files.append(
                repo.extract_file_from_treeish(
                    tree,
                    "debian/changelog",
                )
            )
        run(["dpkg-mergechangelogs"] + [f.name for f in changelog_files] +
            ["debian/changelog"]
        )
        repo.git_run(
            ["--work-tree", ".", "add", "-f", "debian/changelog"],
        )
        cp = repo.git_run(
            ["--work-tree", ".", "write-tree"],
        )
        return decode_binary(cp.stdout).strip()
    except (CalledProcessError, FileNotFoundError):
        logging.error("Unable to find/execute dpkg-mergechangelogs")
        return None
    finally:
        for f in changelog_files:
            f.close()
        repo.git_run(["clean", "-f", "-d"])
        repo.reset_commitish(new)
        repo.checkout_commitish(head_string)

def _tree_after_update_maintainer(repo, commitish_string):
    if repo.raw_repo.head_is_detached:
        head_string = str(repo.raw_repo.head.resolve().peel().id)
    else:
        head_string = repo.raw_repo.head.name[len('refs/heads/'):]

    repo.checkout_commitish(commitish_string)
    try:
        run(["update-maintainer"])
    except (CalledProcessError, FileNotFoundError):
        logging.error("Unable to find/execute update-maintainer")
        return None
    else:
        repo.git_run(
            ["--work-tree", ".", "add", "-f", "-A"],
        )
        cp = repo.git_run(
            ["--work-tree", ".", "write-tree"],
        )
        return decode_binary(cp.stdout).strip()
    finally:
        repo.git_run(["clean", "-f", "-d"])
        repo.reset_commitish(commitish_string)
        repo.checkout_commitish(head_string)

def _check_update_maintainer(repo, commitish_string):
    commitish = repo.get_commitish(commitish_string)
    tree_string = _tree_after_update_maintainer(repo, commitish_string)

    if str(commitish.peel(pygit2.Tree).id) != tree_string:
        error("update-maintainer does not appear to have been run")
        return False
    else:
        success("Verified that update-maintainer has been run")
        return True

def _check_versioning(repo, commitish, expected_version_string):
    version, _ = repo.get_changelog_versions_from_treeish(
        commitish
    )
    if version != expected_version_string:
        error("Version (%s) does not match expected version (%s)",
            version, expected_version_string
        )
        return False
    success("Verified that debian/changelog version is as expected")
    return True

def _next_development_version_string(repo, commitish):
    # given a commitish, return the version object for the next development
    # version
    version, _ = repo.get_changelog_versions_from_treeish(
        commitish
    )
    return gitubuntu.versioning.next_development_version_string(version)

def do_merge_lint(repo, namespace, commitish_string, old, new_base):
    """

    @commitish_string: commitish to lint
    @old: old/ubuntu commitish string
    @new_base: new/debian commitish string
    """
    ret = True
    # for now, assume pkg/ubuntu/devel and pkg/debian/sid are the merge
    # points and that we can do this command. Ideally, we abstract the merge
    # API into a better place
    merge_base_id = str(repo.raw_repo.merge_base(
        repo.get_commitish(old).id,
        repo.get_commitish(new_base).id)
    )
    # 1) check if old/debian, old/ubuntu and new/debian point to what we
    # expect - compare treeishs and commits
    ret = _check_commitish_exists_and_same(
        repo,
        "old/debian",
        "%sold/debian" % namespace,
        merge_base_id,
        check_commit_id=True,
    ) and ret
    ret = _check_commitish_exists_and_same(
        repo,
        "old/ubuntu",
        "%sold/ubuntu" % namespace,
        old,
        check_commit_id=True,
    ) and ret
    ret = _check_commitish_exists_and_same(
        repo,
        "new/debian",
        "%snew/debian" % namespace,
        new_base,
        check_commit_id=True,
    ) and ret
    old_ubuntu_version, _ = repo.get_changelog_versions_from_treeish(old)
    old_ubuntu_tag_version = git_dep14_tag(old_ubuntu_version)
    import_tag = "pkg/import/%s" % old_ubuntu_tag_version

    # 2) does reconstruct tag exist?
    # 2a) does import tag treeish match reconstruct tag treeish?
    reconstruct_tag = "%sreconstruct/%s" % (namespace, old_ubuntu_tag_version)
    if _check_commitish_exists_and_same(
       repo,
       import_tag,
       reconstruct_tag,
       import_tag,
    ):
       # 2b) does deconstruct tag exist?
       # 2b1) does import tag treeish match deconstruct tag treeish?
       deconstruct_tag = "%sdeconstruct/%s" % (
           namespace, old_ubuntu_tag_version
       )
       ret = _check_commitish_exists_and_same(
           repo,
           import_tag,
           deconstruct_tag,
           import_tag,
       ) and ret
    else:
       ret = False

    # 3) does logical tag exist?
    logical_tag = "%slogical/%s" % (
        namespace, old_ubuntu_tag_version
    )
    if _check_commitish_exists(repo, logical_tag):
        # 3a) is the only diff between logical tag and
        # deconstruct tag in debian/changelog and
        # update-maintainer in debian/control
        diff = repo.raw_repo.diff(logical_tag, deconstruct_tag)
        for patch in diff:
            if not _check_deconstruct_to_logical_patch(patch):
                ret = False
        # 3b) only lint further if 3.0
        # TODO: if 3.0 (quilt), the only changes should be in quilt
        # patches
    else:
        ret = False
    # result of running merge-changelogs on the new_base
    new_merge_changelogs_treeish = tree_after_merge_changelogs(
        repo,
        old,
        new_base,
    )
    # 4) has merge-changelogs been run?
    # 5) does changelog in new branch only have add hunks, and only at the
    # top relative to new/debian, relative to merge-changelogs result
    ret = _check_changelog_addition(
        repo,
        new_merge_changelogs_treeish,
        commitish_string,
    ) and ret
    # 6) has update-maintainer been run?
    ret = _check_update_maintainer(repo, commitish_string) and ret
    # 7) does versioning make sense?
    ret = _check_versioning(
        repo,
        commitish_string,
        _next_development_version_string(repo, new_base),
    ) and ret
    # 8) TODO: list old logical delta for convenience
    # 9) TODO: list new logical delta for convenience
    # 10) TODO: compare side-by-side for delta we can determine has been
    # carried
    # forward
    # 11) TODO: compare side-by-side for delta we cannot find any longer
    # 12) TODO: compare side-by-side for delta that is new

    return ret

def do_change_lint(repo, commitish_string, pkg_remote_branch_string):
    """
    @commitish_string: commitish to lint
    """
    ret = True
    dist = repo.get_changelog_distribution_from_treeish(commitish_string)
    # Don"t need most arguments here as we"re only grabbing some
    # data from launchpad about the active series
    ubuntu_source_information = GitUbuntuSourceInformation("ubuntu")
    # 1) does changelog in new branch only have additions at the top
    # relative to target
    ret = _check_changelog_addition(
        repo,
        pkg_remote_branch_string,
        commitish_string,
    ) and ret
    # 2) does versioning make sense?
    if dist in ["devel", ubuntu_source_information.active_series_name_list[0]]:
        ret = _check_versioning(
            repo,
            commitish_string,
            _next_development_version_string(repo, "pkg/ubuntu/devel")
        ) and ret
    elif dist in ubuntu_source_information.stable_series_name_list:
        ret = _check_versioning(
            repo,
            commitish_string,
            gitubuntu.versioning.next_sru_version_string(
                next(
                    s
                    for s in ubuntu_source_information.active_series
                    if s.name == dist
                ),
                repo.get_changelog_srcpkg_from_treeish(commitish_string),
            ),
        ) and ret
    else:
        error("Targetted distribution (%s) is not active", dist)
        ret = False
    # 3) has update-maintainer been run?
    ret = _check_update_maintainer(repo, commitish_string) and ret
    return ret

def derive_lint_namespace(repo, commitish_string):
    return _derive_lint_namespace(
        commitish_string=commitish_string,
        remote_names=[
            r.name for r in repo.raw_repo.remotes
        ],
    )

def derive_target_branch(repo, commitish_string, namespace='pkg'):
    return _derive_target_branch_string(
        repo.nearest_remote_branches(commitish_string, namespace)
    )

# git ubuntu clone <pkgname>
# cd <pkgname>
# git ubuntu remote add <coworker>
# git checkout <coworker>/<branch>
# git ubuntu lint
# assume repository already exists
def do_lint(
    repo,
    commitish,
    target_branch=None,
    lint_namespace=None,
    verbose=False,
):
    """Entry point for lint subcommand

    @repo: GitUbuntuRepository containing @commitish to lint
    @commitish: commitish to lint
    @target_branch: branch to target commitish's changes to. Typically a
    remote branch in pkg/.
    @lint_namespace: string namespace (without trailing /) in which to
    find tags for merges.
    @verbose: if True, also emit success statements

    If target_branch is None, it will be derived from the nearest remote
    branch.

    If lint_namespace is None, it will be derived from @commitish.

    Returns 0 if the lint succeeds; 1 otherwise.
    """
    global _verbose
    _verbose = verbose

    if commitish:
        try:
            commitish_obj = repo.get_commitish(commitish)
            commitish_string = commitish
        except Exception as e:
            logging.error("%s is not a defined object in this git "
                          "repository: %s", commitish, e
                         )
            return 1
    else:
        commitish_obj = repo.raw_repo.head.peel(pygit2.Commit)
        if repo.raw_repo.head_is_detached:
            commitish_string = 'HEAD'
        else:
            for head in repo.local_branches:
                if head.is_head():
                    commitish_string = head.branch_name
                    break
            else:
                logging.error("HEAD is not detached, but unable to "
                    "determine what local branch HEAD points to."
                )
                return 1
    commitish_id = str(commitish_obj.id)

    if lint_namespace is None:
        try:
            namespace = derive_lint_namespace(repo, commitish_string)
        except LintNamespaceError:
            sys.exit(1)
    else:
        namespace = lint_namespace
        if len(namespace) != 0:
            namespace = namespace + "/"

    if target_branch:
        pkg_remote_branch_string = target_branch
    else:
        pkg_remote_branch_string = derive_target_branch(repo, commitish_string)
        if len(pkg_remote_branch_string) == 0:
            sys.exit(1)

    if 'debian' in pkg_remote_branch_string:
        lint_pass = do_merge_lint(
            repo,
            namespace,
            commitish_string,
            'pkg/ubuntu/devel',
            'pkg/debian/sid',
        )
    else:
        lint_pass = do_change_lint(
            repo,
            commitish_string,
            pkg_remote_branch_string,
        )

    if lint_pass:
        print("All lint checks passed")
        return 0
    else:
        print("Some lint checks failed. Please investigate.")
        return 1
