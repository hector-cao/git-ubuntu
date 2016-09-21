## Running the ubuntu usd importer ##
This just covers how to run the [`usd-importer`](https://code.launchpad.net/~usd-import-team/usd-importer/+git/usd-importer) (Ubuntu Server Dev importer).

## Getting via git ##

1. Get usd-importer from git

        $ git clone git://git.launchpad.net/usd-importer usd-importer
or

        $ git clone https://git.launchpad.net/usd-importer usd-importer
or

        $ git clone git+ssh://git.launchpad.net/usd-importer usd-importer
 

2. Put it in your PATH

        $ PATH="$PWD/usd-importer:$PATH"

3. Get necessary dependencies

        $ sudo apt-get update install -qy
        $ deps="dpkg-dev python3-debian python3-launchpadlib python3-pygit2 python3-ubuntutools python3-pkg-resources"
        $ sudo apt-get install -qy $deps

## Getting via snap ##
Untested, but in theory there is a snap.

1. install the snap

        $ snap install usd-importer

## Running ##

 * For local usage

   usd-import will push to launchpad git by default.  If you just want to get a git repo locally of a given package, then:
   
        $ PKG=uvtool
        $ usd-import -v --no-push --directory=./$PKG $PKG

 * As member of [usd-import-team](https://launchpad.net/~usd-import-team) for official publishing.

        $ PKG=uvtool
        $ LP_USER=smoser  # your launchpad user name if different from $USER
        $ usd-import -v --directory=$PKG --lp-user=$LP_USER --lp-owner=usd-import-team $PKG


## View Output ##
If you did a local checkout with `--directory=./$PKG` then you'll have a git repository in `./$PKG/git`.

    $ GIT_DIR=./$PKG/git git branch 
    ubuntu/saucy
    ubuntu/saucy-proposed
    ubuntu/trusty
    ubuntu/trusty-proposed
    ubuntu/utopic
    ubuntu/utopic-proposed
    ubuntu/vivid
    ubuntu/vivid-proposed
    ubuntu/wily
    ubuntu/xenial
    ubuntu/yakkety

If you did `--lp-owner=usd-import-team`, then your repo should be listed in web view at [https://code.launchpad.net/~usd-import-team/+git].  And it should be able to be cloned with:

    $ git clone https://git.launchpad.net/~usd-import-team/ubuntu/+source/$PKG
or

    $ git clone lp:~usd-import-team/ubuntu/+source/$PKG


## Links ##
 * [GitWorkflow Wiki page](https://wiki.ubuntu.com/UbuntuDevelopment/Merging/GitWorkflow)
 * [Launchpad git for usd-importer](https://code.launchpad.net/~usd-import-team/usd-importer/+git/usd-importer)
 * [Git view of usd-importer](https://git.launchpad.net/usd-importer)
