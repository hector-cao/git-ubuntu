#!/bin/bash

/usr/sbin/sendmail -t <<EOF
To: usd-import-announce@lists.canonical.com
From: usd-importer-do-not-mail@canonical.com
Subject: Importer system failure: ${1}
Content-Transfer-Encoding: 8bit
Content-Type: text/plain; charset=UTF-8

## Service Status ##

$(systemctl --user status --full "usd-importer")


## Journal Log Tail ##

$(journalctl --user-unit=usd-importer.service -n 100 --no-pager)
EOF

