#!/usr/bin/python3

def main():
    try:
        import argparse
        import sys
        from usd.importer import parse_args as import_parse_args
        from usd.buildpackage import parse_args as buildpackage_parse_args
        known_subcommands = ['import', 'buildpackage']

        parser = argparse.ArgumentParser(
            description='Ubuntu Server Dev git tool',
            formatter_class=argparse.ArgumentDefaultsHelpFormatter,
            epilog='More information is available at https://wiki.ubuntu.com/UbuntuDevelopment/Merging/GitWorkflow.'
                                        )
        subparsers = parser.add_subparsers(dest='subcommand',
                                           help=argparse.SUPPRESS,
                                           metavar='[%s]' % '|'.join(known_subcommands)
                                          )
        # This help ends up not being very useful to the end user
        # subparsers.required = True

        import_parse_args(parser, subparsers)
        buildpackage_parse_args(parser, subparsers)

        args = parser.parse_args()
        if 'subcommand' not in args or args.subcommand is None:
            parser.print_usage()
            sys.exit(1)
        args.func(args)
    except KeyboardInterrupt:
        sys.stderr.write('User abort\n')
        sys.exit(130)

if __name__ == '__main__':
    main()
