"""Prepare an upload by pushing rich history

This subcommand provides two further subcommands: "args" and "mangle". Both
subcommands first "git push" so that the rich history is made available to the
importer when it later imports your upload. They then diverge in how they
provide a pointer to that rich history.

The "args" subcommand prints command line arguments suitable to provide to
another command that will generate the changes file. It defaults to printing
output suitable for passing to "dpkg-buildpackage".

The "mangle" subcommand mangles an existing changes file to add the required
fields. It requires a single positional argument pointing to the changes file
to mangle.
"""
import argparse
import os
import re
import sys

import debian.deb822
import pygit2

import gitubuntu.importer
import gitubuntu.git_repository


# The user needs to include Vcs-Git, Vcs-Git-Ref and Vcs-Git-Commit headers in
# their changes file in order for the git-ubuntu importer service to later find
# the rich history pushed by this command. The following format strings provide
# the expansions needed for users of the different build commands.
OUTPUT_FORMATS = {
    'dpkg-buildpackage': "--changes-option=-DVcs-Git={Vcs-Git}"
        " --changes-option=-DVcs-Git-Ref={Vcs-Git-Ref}"
        " --changes-option=-DVcs-Git-Commit={Vcs-Git-Commit}",
    'sbuild': "--debbuildopt=--changes-option=-DVcs-Git={Vcs-Git}"
        " --debbuildopt=--changes-option=-DVcs-Git-Ref={Vcs-Git-Ref}"
        " --debbuildopt=--changes-option=-DVcs-Git-Commit={Vcs-Git-Commit}",
}

# Rewrite rule for VCS URLs. See LP: #1942985
URL_REWRITE = (
    # From
    # https://git.launchpad.net/launchpad/tree/lib/lp/app/validators/name.py,
    # valid characters in Launchpad usernames are a-z, 0-9, +, . and -. There
    # are other constraints, but for our purposes they don't matter. We aren't
    # using this for validation; only to ensure that we match all valid
    # Launchpad usernames, but don't accidentally match non-Launchpad URLs. We
    # also deliberately include capitals in case they are treated
    # case-insensitively further down the line, so as to not accidentally be
    # more restrictive than necessary.
    re.compile(r'^(?:git\+)?ssh://(?:[A-Za-z0-9\+\.\-]+@)?git\.launchpad\.net/'),
    'https://git.launchpad.net/',
)


def parse_args(subparsers=None, base_subparsers=None):
    kwargs = dict(
        description="Push a branch for subsequent upload with dput",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    if base_subparsers:
        kwargs['parents'] = base_subparsers
    if subparsers:
        parser = subparsers.add_parser('prepare-upload', **kwargs)
    else:
        parser = argparse.ArgumentParser(**kwargs)
    parser.add_argument('--remote', type=str, help="Remote to push to")
    parser.add_argument('--branch', type=str, help="Branch to push")
    level2_subparsers = parser.add_subparsers(required=True)
    printargs_subparser = level2_subparsers.add_parser('args')
    printargs_subparser.set_defaults(func=cli_printargs)
    printargs_subparser.add_argument(
        '--output-format',
        choices=OUTPUT_FORMATS.keys(),
        default='dpkg-buildpackage',
        help="Output format",
    )
    manglechanges_subparser = level2_subparsers.add_parser('mangle')
    manglechanges_subparser.set_defaults(func=cli_manglechanges)
    manglechanges_subparser.add_argument('changes_file_path')
    if not subparsers:
        return parser.parse_args()
    return "prepare-upload - %s" % kwargs['description']


def push(
    repo,
    remote=None,
    branch=None,
):
    """Push to a remote and return suitable rich history reference headers

    :param GitUbuntuRepository repo: the local repository to push from
    :param str remote: the name of the remote to push to. If None, then use
        repo.lp_user.
    :param str branch: the name of the local branch to push. If None, use what
        HEAD points to.
    :rtype: dict
    :returns: a dict providing the additional key/value metadata to add to the
        changes file that references the commit just pushed as the commit to
        use for rich history import when later seen by the git-ubuntu importer.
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

    # Rewrite rule for VCS URLs. See LP: #1942985
    vcs_git = URL_REWRITE[0].sub(URL_REWRITE[1], pygit2_remote.url)

    vcs_git_ref = ref.name
    vcs_git_commit = str(commit.id)

    # Pre-empt any failure with later input validation of the headers we will
    # generate after we push. If these assertions fail, then the later import
    # will refuse to accept this rich history, so better that we fail now so
    # the uploader knows there's some kind of problem, rather than later when
    # the importer will silently throw away the rich history that the uploader
    # pushed.
    #
    # However, we don't know of any actual case when this might happen, so
    # these are assertions rather than fully UX-compliant error paths.
    assert gitubuntu.importer.VCS_GIT_URL_VALIDATION.fullmatch(vcs_git)
    assert vcs_git.startswith(
        gitubuntu.importer.LAUNCHPAD_GIT_HOSTING_URL_PREFIX,
    )
    assert gitubuntu.importer.VCS_GIT_REF_VALIDATION.fullmatch(vcs_git_ref)
    assert gitubuntu.importer.VCS_GIT_COMMIT_VALIDATION.fullmatch(
        vcs_git_commit,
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

    return {
        'Vcs-Git': vcs_git,
        'Vcs-Git-Ref': vcs_git_ref,
        'Vcs-Git-Commit': vcs_git_commit,
    }


def mangle_changes(changes_file_path, headers):
    """Mangle a changes file with the given headers

    Replace the changes file at the given path with one that has the given
    headers overridden. If the changes file was previously signed, the
    signature will be removed.

    To avoid the risk of ending up with corrupted changes files, this writes to
    a new file and then does an atomic rename over the old path.

    :param str changes_file_path: path to the changes file to mangle
    :param dict headers: headers to override with
    :returns: None
    """
    mangled_changes_file_path = f'{changes_file_path}_mangled'

    with open(changes_file_path) as f:
        changes = debian.deb822.Changes(f)
    for k, v in headers.items():
        changes[k] = v
    with open(mangled_changes_file_path, 'wb') as f:
        changes.dump(f)
    os.rename(mangled_changes_file_path, changes_file_path)


def cli_printargs(args):
    """Entry point for the args subcommand"""
    try:
        repo = gitubuntu.git_repository.GitUbuntuRepository('.')
        headers = push(
            repo=repo,
            remote=args.remote,
            branch=args.branch,
        )
    except:
        print("--git-ubuntu-prepare-upload-args-failed")
        raise
    else:
        print(OUTPUT_FORMATS[args.output_format].format(**headers))
        return 0


def cli_manglechanges(args):
    """Entry point for the mangle subcommand"""
    repo = gitubuntu.git_repository.GitUbuntuRepository('.')
    headers = push(
        repo=repo,
        remote=args.remote,
        branch=args.branch,
    )
    mangle_changes(changes_file_path=args.changes_file_path, headers=headers)
