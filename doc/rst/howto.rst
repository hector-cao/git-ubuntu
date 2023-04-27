How-to guides
=============

Not up-to-date debugging
------------------------

1. Compare against https://launchpad.net/ubuntu/+source/<package>/+publishinghistory
2. Ask an admin if it's queued
3. Developer debug necessary

Deletion not followed
---------------------

See `LP: #1852389 <https://bugs.launchpad.net/git-ubuntu/+bug/1852389>`_.

* Base on what is appropriate; both the deleted version and the currently present version are fine, depending
* Rich history import doesn't care; it just expects your changelog parent to match your rich history base, and that'll generally be true anyway.
* You can't upload the same version that was deleted, so you may need to "jump" past that version. Exception: in a stable release, ubuntu1 -> ubuntu2 (deleted) -> ubuntu1.1 works.
