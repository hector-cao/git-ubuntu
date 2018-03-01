import argparse
from contextlib import redirect_stdout
import io
import logging
import os
import shutil
import tempfile
import urllib.parse
import gitubuntu.clone
import gitubuntu.lint
from gitubuntu.__main__ import top_level_defaults
from gitubuntu.git_repository import (
    GitUbuntuRepository,
    GitUbuntuRepositoryFetchError,
)
from gitubuntu.source_information import launchpad_login_auth


def parse_args(subparsers=None, base_subparsers=None):
    kwargs = dict(
        description="Given a Launchpad MP URL, perform a review (EXPERIMENTAL)",
        formatter_class=argparse.RawTextHelpFormatter,
    )
    if base_subparsers:
        kwargs["parents"] = base_subparsers
    if subparsers:
        parser = subparsers.add_parser("review", **kwargs)
        parser.set_defaults(func=cli_main)
    else:
        parser = argparse.ArgumentParser(**kwargs)

    parser.add_argument(
        "url",
        type=str,
        help="Full URL of Launchpad Merge Proposal to review",
    )
    parser.add_argument(
        '--clone',
        action='store_true',
        help="Create a new local repository by cloning, rather than "
             "using the repository at the current directory.",
    )
    parser.add_argument(
        '--add-comment',
        action='store_true',
        help="Add a comment to the MP with the lint results. "
             "This may also change the review state",
    )

    if not subparsers:
        return parser.parse_args()
    return "review - %s" % kwargs["description"]


def cli_main(args):
    return main(
        args.clone,
        args.url,
        args.add_comment,
    )

def main(clone, url, add_comment):
    """Entry point to review

    Arguments:
    @clone: if True, clone into a new local repository first.
    @url: string URL of MP to review
    @add_comment: if True, update the MP with the review results.

    Returns 0 if the review completed successfully (this does not
    indicate the review resulted in an approval of the MP); 1 otherwise.
    """
    lp_path = urllib.parse.urlparse(url).path
    lp = launchpad_login_auth()
    mp = lp.load(lp_path)
    target_url = mp.target_git_repository.git_https_url
    target_branch = mp.target_git_path[len('refs/heads/'):]
    try:
        idx = target_url.index('~')
        target_user = target_url[idx+1:target_url.index('/', idx)]
    except ValueError:
        logging.error(
             "Unable to determine target user from %s",
             target_url,
        )
        return 1
    if target_user != 'usd-import-team':
        logging.error(
            "Performing arbitrary reviews is not yet supported (user %s "
            "specified).",
            target_user
        )
        return 1
    if 'applied' in target_branch:
        logging.error(
            "Upload tagging a patches-applied upload is not supported."
        )

    source_url = mp.source_git_repository.git_https_url
    source_branch = mp.source_git_path[len('refs/heads/'):]
    try:
        idx = source_url.index('~')
        source_user = source_url[idx+1:source_url.index('/', idx)]
    except ValueError:
        logging.error(
             "Unable to determine source user from %s",
             source_url,
        )
        return 1
    srcpkg = target_url.split('/')[-1]
    if clone:
        repo = gitubuntu.clone.main(package=srcpkg)
    else:
        repo = GitUbuntuRepository('.')
        try:
            repo.fetch_base_remotes()
        except GitUbuntuRepositoryFetchError:
            return 1
    os.chdir(repo.local_dir)
    repo.add_remote(
        pkgname=srcpkg,
        repo_owner=source_user,
        remote_name=source_user,
    )
    try:
        repo.fetch_remote(remote_name=source_user)
    except GitUbuntuRepositoryFetchError:
        return 1

    logging.info(
        "Linting merge of %s/%s into pkg/%s" % (
            source_user,
            source_branch,
            target_branch
        )
    )
    f = io.StringIO()
    with redirect_stdout(f):
        result = gitubuntu.lint.do_lint(
            repo=repo,
            commitish='%s/%s' % (source_user, source_branch),
            target_branch='pkg/%s' % target_branch,
            verbose=True,
        )
    lint_out = f.getvalue()
    logging.info('git ubuntu lint result:')
    print(lint_out, end='')
    if add_comment:
        if result == 0:
            vote='Approve'
        else:
            vote='Needs Fixing'
        logging.info("Adding a %s comment to the MP", vote)
        mp.createComment(
            content=lint_out,
            vote=vote,
            subject="Automated lint result",
        )

    return 0
