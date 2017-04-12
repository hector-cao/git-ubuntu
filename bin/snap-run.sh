#!/bin/sh

export LD_LIBRARY_PATH="$SNAP/usr/lib/x86_64-linux-gnu"
exec "$SNAP/usr/bin/python3" "$SNAP/bin/usd" "$@"
