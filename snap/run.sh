#!/bin/sh

export PERL5LIB=$SNAP/usr/share/perl5:$SNAP/usr/share/perl/5.22.1:$SNAP/usr/lib/`uname -m`-linux-gnu/perl/5.22.1
export I18NPATH=$SNAP/usr/share/i18n
export LOCPATH=$SNAP_USER_DATA

LANG=en_US
ENC=UTF-8
LOC="$LANG.$ENC"

if [ ! -e $SNAP_USER_DATA/$LOC ]; then
    localedef --prefix=$SNAP_USER_DATA -f $ENC -i $LANG $SNAP_USER_DATA/$LOC
fi

export LC_ALL=$LOC
export LANG=$LOC
export LANGUAGE=${LANG%_*}


exec usd-import $@
