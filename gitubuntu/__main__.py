#!/usr/bin/env python3

def main():
    try:
        import argparse
        import logging
        from os import isatty
        import shutil
        from subprocess import CalledProcessError
        import sys
        import textwrap
        from gitubuntu.importer import GitUbuntuImport
        from gitubuntu.build import GitUbuntuBuild
        from gitubuntu.buildsource import GitUbuntuBuildSource
        from gitubuntu.merge import GitUbuntuMerge
        from gitubuntu.clone import GitUbuntuClone
        from gitubuntu.tag import GitUbuntuTag
        from gitubuntu.queue import GitUbuntuQueue
        from gitubuntu.importlocal import GitUbuntuImportLocal
        from gitubuntu.importppa import GitUbuntuImportPPA
        from gitubuntu.remote import GitUbuntuRemote
        from gitubuntu.submit import GitUbuntuSubmit
        from gitubuntu.lint import GitUbuntuLint
        from gitubuntu.run import run

        try:
            pkg = 'python3-pkg-resources'
            import pkg_resources
            pkg = 'python3-argcomplete'
            import argcomplete
        except:
            logging.error('Is %s installed?', pkg)
            sys.exit(1)

        logging.getLogger('keyring').setLevel(logging.WARNING)

        known_subcommands = {'import':GitUbuntuImport,
                             'build':GitUbuntuBuild,
                             'build-source':GitUbuntuBuildSource,
                             'merge':GitUbuntuMerge,
                             'clone':GitUbuntuClone,
                             'tag':GitUbuntuTag,
                             'queue':GitUbuntuQueue,
                             'import-local':GitUbuntuImportLocal,
                             'import-ppa':GitUbuntuImportPPA,
                             'remote':GitUbuntuRemote,
                             'submit':GitUbuntuSubmit,
                             'lint':GitUbuntuLint,
                            }

        known_network_subcommands = {'import', 'import-local',
                                     'import-ppa', 'clone', 'build',
                                     'build-source', 'queue',
                                     'remote', 'submit'}

        parser = argparse.ArgumentParser(
            description='Ubuntu git development tool',
            formatter_class=argparse.RawTextHelpFormatter,
            epilog='More information is available at https://wiki.ubuntu.com/UbuntuDevelopment/Merging/GitWorkflow.'
                                        )
        subparsers = parser.add_subparsers(dest='subcommand',
                                           help='',
                                           metavar='%s' % '|'.join(sorted(known_subcommands))
                                          )
        # This help ends up not being very useful to the end user
        # subparsers.required = True

        # common flags to all subcommands
        base_subparser = argparse.ArgumentParser(add_help=False)
        base_subparser.add_argument('-v', '--verbose', action='store_true',
                                    help='Increase verbosity')
        network_base_subparser = argparse.ArgumentParser(add_help=False)
        network_base_subparser.add_argument(
                                    '--retries', type=int,
                                    help='Number of times to attempt to retry '
                                         'downloading from Launchpad.',
                                    default=3
                                   )
        network_base_subparser.add_argument(
                                    '--retry-backoffs',
                                    type=lambda s : [int(item) for item in s.split(',')],
                                    help='Comma-separated list of backoffs in '
                                         'seconds to use between each retry '
                                         'attempt. Default is exponential backoff.',
                                    default=argparse.SUPPRESS
                                   )
        known_protos = ['git', 'http', 'https']
        network_base_subparser.add_argument(
                                    '--proto',
                                    metavar='[%s]' % '|'.join(known_protos),
                                    choices=known_protos,
                                    help='Specify protocol to use for fetch. Default: %(default)s',
                                    default='https'
                                   )

        width, _ = shutil.get_terminal_size()
        subhelp_width = width - 30
        for sub in sorted(known_subcommands):
            s = known_subcommands[sub]()
            if sub in known_network_subcommands:
                help_text = s.parse_args(subparsers, [base_subparser, network_base_subparser])
            else:
                help_text = s.parse_args(subparsers, [base_subparser])
            subparsers.help += '\n'
            subparsers.help += '\n'.join(textwrap.wrap(help_text,
                                                       subhelp_width,
                                                       break_on_hyphens=False
                                                      )
                                        )
        help_text = '\n'.join(textwrap.wrap('File specifying '
                                            'parent-child relationship '
                                            'overrides as:',
                                            subhelp_width
                                           )
                             )
        help_text += '\n'
        help_text += '<pkgname> <child version> <publish parent version> <changelog parent version>\n'
        help_text += '\n'.join(textwrap.wrap('with one override per '
                                             'line.',
                                             subhelp_width
                                            )
                              )
        help_text += '\ndefault=%(default)s'
        parser.add_argument('-P', '--parentfile', type=str,
                            help=argparse.SUPPRESS,
                            default=pkg_resources.resource_filename(
                                'gitubuntu',
                                'parent_overrides.txt'
                                                                   )
                           )
        help_text = '\n'.join(textwrap.wrap('File specifying source '
                                            'files to use instead of '
                                            'Launchpad to work around '
                                            'source file shadowing: ',
                                            subhelp_width
                                           )
                             )
        help_text += '\n'
        help_text += '<pkgname> <version> <URL of DSC file> <URLs of orig files>\n'
        help_text += '\n'.join(textwrap.wrap('with one package per line. '
                                             '\'-\' for the DSC file '
                                             'indicates to use the one '
                                             'from Launchpad.'
                                            )
                              )
        help_text += '\ndefault=%(default)s'
        parser.add_argument('-L', '--pullfile', type=str,
                            help=argparse.SUPPRESS,
                            default=pkg_resources.resource_filename(
                                'gitubuntu',
                                'pull_overrides.txt'
                                                                   )
                           )

        argcomplete.autocomplete(parser)
        args = parser.parse_args()
        if 'subcommand' not in args or args.subcommand is None:
            parser.print_help()
            sys.exit(1)

        # fragile, assumes developers will pass the base_subparser above
        # should make this structural in the classes
        if args.verbose:
            logging.basicConfig(level=logging.DEBUG,
                                format='%(asctime)s - %(levelname)s:%(message)s',
                                datefmt='%m/%d/%Y %H:%M:%S',
                               )
        else:
            logging.basicConfig(level=logging.INFO,
                                format='%(asctime)s - %(levelname)s:%(message)s',
                                datefmt='%m/%d/%Y %H:%M:%S',
                               )
        if args.subcommand in known_network_subcommands:
            try:
                retry_backoffs = args.retry_backoffs
                if len(retry_backoffs) != args.retries:
                    logging.error('Number of backoffs specified in '
                                  '--retry-backoffs must match --retries.'
                                 )
                    sys.exit(1)
            except AttributeError:
                args.retry_backoffs = [2 ** i for i in range(args.retries)]

        try:
            run(
                ['git', 'config', 'gitubuntu.lpuser'],
                verbose_on_failure=False,
            )
        except CalledProcessError:
            if isatty(sys.stdin.fileno()):
                user = input("gitubuntu.lpuser is not set. What is your "
                    "Launchpad username? We will set this in your "
                    "personally global git configuration for you. "
                    "To abort, press Enter.\nUsername: "
                )
                if len(user) == 0:
                    logging.error('git-ubuntu requires a launchpad user')
                    sys.exit(1)
                else:
                    logging.warning('Setting the Launchpad user for '
                                    'git-ubuntu to %s with '
                                    '`git config --global gitubuntu.lpuser %s`.',
                                    user, user)
                    run(['git', 'config', '--global', 'gitubuntu.lpuser', user])
            else:
                logging.error('Not connected to a TTY and no '
                              'git-ubuntu lpuser defined. Please run '
                              '`git config --global gitubuntu.lpuser '
                              '<Launchpad username>` and re-run this '
                              'command.')
                sys.exit(1)

        args.func(args)
    except KeyboardInterrupt:
        sys.stderr.write('User abort\n')
        sys.exit(130)

if __name__ == '__main__':
    main()
