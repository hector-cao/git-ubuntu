#!/bin/sh

exec LD_LIBRARY_PATH="$SNAP/usr/lib/x86_64-linux-gnu" "$SNAP/usr/bin/python3" "$SNAP/bin/usd" "$@"
