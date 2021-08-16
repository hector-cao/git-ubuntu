import argparse
import sys

import pygit2

import gitubuntu.importer
import gitubuntu.git_repository


# The user needs to include Vcs-Git, Vcs-Git-Ref and Vcs-Git-Commit headers in
# their changes file in order for the git-ubuntu importer service to later find
# the rich history pushed by this command. The following format strings provide
# the expansions needed for users of the different build commands.
OUTPUT_FORMATS = {
    'dpkg-buildpackage': "--changes-option=-DVcs-Git={url}"
        " --changes-option=-DVcs-Git-Ref={ref}"
        " --changes-option=-DVcs-Git-Commit={commit}",
    'sbuild': "--debbuildopt=--changes-option=-DVcs-Git={url}"
        " --debbuildopt=--changes-option=-DVcs-Git-Ref={ref}"
        " --debbuildopt=--changes-option=-DVcs-Git-Commit={commit}",
}


def parse_args(subparsers=None, base_subparsers=None):
    kwargs = dict(
        description="Push a branch for subsequent upload with dput",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    if base_subparsers:
        kwargs['parents'] = base_subparsers
    if subparsers:
        parser = subparsers.add_parser('push-for-upload', **kwargs)
        parser.set_defaults(func=cli_main)
    else:
        parser = argparse.ArgumentParser(**kwargs)
    parser.add_argument('--remote', type=str, help="Remote to push to")
    parser.add_argument('--branch', type=str, help="Branch to push")
    parser.add_argument(
        '--output-format',
        choices=OUTPUT_FORMATS.keys(),
        default='dpkg-buildpackage',
        help="Output format",
    )
    if not subparsers:
        return parser.parse_args()
    return "push-for-upload - %s" % kwargs['description']


def main(
    repo,
    remote=None,
    branch=None,
    output_format=OUTPUT_FORMATS['dpkg-buildpackage'],
):
    """Push to a remote and return suitable rich history reference headers

    :param GitUbuntuRepository repo: the local repository to push from
    :param str remote: the name of the remote to push to. If None, then use
        repo.lp_user.
    :param str branch: the name of the local branch to push. If None, use what
        HEAD points to.
    :param str output_format: the string format of the parameters to return.
        The format() method will be called on this string with url, ref and
        commit arguments. See OUTPUT_FORMAT for how it is commonly expanded.
    :rtype: str
    :returns: a space-separated string providing appropriate options that can
        be supplied to the build command to generate a changes file that
        references the commit just pushed as the commit to use for rich history
        import when later seen by the git-ubuntu importer.
    """
    if not remote:
        remote = repo.lp_user

    if branch:
        commit, ref = repo.raw_repo.resolve_refish(branch)
        # ref might be None if the given branch parameter isn't actually a
        # branch (eg. is a commit)
        assert ref
    else:
        assert not repo.raw_repo.head_is_detached
        ref = repo.raw_repo.head
        commit = ref.peel(pygit2.Commit)

    pygit2_remote = repo.raw_repo.remotes[remote]

    # Pre-empt any failure with later input validation of the headers we will
    # generate after we push. If these assertions fail, then the later import
    # will refuse to accept this rich history, so better that we fail now so
    # the uploader knows there's some kind of problem, rather than later when
    # the importer will silently throw away the rich history that the uploader
    # pushed.
    #
    # However, we don't know of any actual case when this might happen, so
    # these are assertions rather than fully UX-compliant error paths.
    assert gitubuntu.importer.VCS_GIT_URL_VALIDATION.fullmatch(
        pygit2_remote.url,
    )
    assert pygit2_remote.url.startswith(
        gitubuntu.importer.LAUNCHPAD_GIT_HOSTING_URL_PREFIX,
    )
    assert gitubuntu.importer.VCS_GIT_REF_VALIDATION.fullmatch(ref.name)
    assert gitubuntu.importer.VCS_GIT_COMMIT_VALIDATION.fullmatch(
        str(commit.id),
    )

    # pygit2's push method seems to demand authentication even though none is
    # needed in the common case that ssh keys are in use
    repo.git_run(
        ['push', remote, '%s:%s' % (ref.name, ref.name)],
        stdout=sys.stderr,  # we do want the user to see this output, but
                            # cannot send it to stdout as that would interfere
                            # with the output of the push-for-upload command
                            # itself that needs to be captured by the user to
                            # pass to their build command.
        stderr=None,  # we do want the user to see this output
    )

    return output_format.format(
        url=pygit2_remote.url,
        ref=ref.name,
        commit=str(commit.id),
    )


def cli_main(args):
    repo = gitubuntu.git_repository.GitUbuntuRepository('.')
    print(main(
        repo=repo,
        remote=args.remote,
        branch=args.branch,
        output_format=OUTPUT_FORMATS[args.output_format],
    ))
    return 0
