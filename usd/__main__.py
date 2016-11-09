#!/usr/bin/python3

def main():
    try:
        import argparse
        import shutil
        import sys
        import textwrap
        from usd.importer import USDImport
        from usd.build import USDBuild
        from usd.buildsource import USDBuildSource
        from usd.merge import USDMerge
        from usd.clone import USDClone
        known_subcommands = {'import':USDImport,
                             'build':USDBuild,
                             'build-source':USDBuildSource,
                             'merge':USDMerge,
                             'clone':USDClone
                            }

        parser = argparse.ArgumentParser(
            description='Ubuntu Server Dev git tool',
            formatter_class=argparse.RawTextHelpFormatter,
            epilog='More information is available at https://wiki.ubuntu.com/UbuntuDevelopment/Merging/GitWorkflow.'
                                        )
        subparsers = parser.add_subparsers(dest='subcommand',
                                           help='',
                                           metavar='%s' % '|'.join(sorted(known_subcommands))
                                          )
        # This help ends up not being very useful to the end user
        # subparsers.required = True

        width, _ = shutil.get_terminal_size()
        subhelp_width = width - 30
        for sub in sorted(known_subcommands):
            s = known_subcommands[sub]()
            help_text = s.parse_args(subparsers)
            subparsers.help += '\n'
            subparsers.help += '\n'.join(textwrap.wrap(help_text,
                                                       subhelp_width,
                                                       break_on_hyphens=False
                                                      )
                                        )

        args = parser.parse_args()
        if 'subcommand' not in args or args.subcommand is None:
            parser.print_help()
            sys.exit(1)
        sys.argv = sys.argv[1:]
        args.func()
    except KeyboardInterrupt:
        sys.stderr.write('User abort\n')
        sys.exit(130)

if __name__ == '__main__':
    main()
