#!/bin/sh

export PATH="$SNAP/usr/local/sbin:$SNAP/usr/local/bin:$SNAP/usr/sbin:$SNAP/usr/bin:$SNAP/sbin:$SNAP/bin:$PATH"
export LD_LIBRARY_PATH="$SNAP/usr/lib/x86_64-linux-gnu"
exec "$SNAP/usr/bin/python3" "$SNAP/bin/usd" "$@"
