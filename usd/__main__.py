#!/usr/bin/python3

def main():
    try:
        import argparse
        import sys
        from usd.importer import USDImport
        from usd.build import USDBuild
        from usd.merge import USDMerge
        from usd.clone import USDClone
        known_subcommands = ['import', 'build', 'merge', 'clone']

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

        i = USDImport()
        help_text = i.parse_args(subparsers)
        subparsers.help += '\n'
        subparsers.help += help_text
        b = USDBuild()
        help_text = b.parse_args(subparsers)
        subparsers.help += '\n'
        subparsers.help += help_text
        m = USDMerge()
        help_text = m.parse_args(subparsers)
        subparsers.help += '\n'
        subparsers.help += help_text
        c = USDClone()
        help_text = c.parse_args(subparsers)
        subparsers.help += '\n'
        subparsers.help += help_text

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
