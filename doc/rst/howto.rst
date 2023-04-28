How-to guides
=============

Find out why a git-ubuntu package repository is not up-to-date
--------------------------------------------------------------

1. Check :code:`https://git.launchpad.net/ubuntu/+source/<package>` to see when
   git-ubuntu last updated the package repository.
2. Check
   :code:`https://launchpad.net/ubuntu/+source/<package>/+publishinghistory` to
   see when the package was last updated by Launchpad.
3. Ask an admin if it's pending or errored in the queue.
4. If there are no other signs, then developer debug is probably necessary.

Dealing with the case that a package version was deleted from the archive
-------------------------------------------------------------------------

See `LP: #1852389 <https://bugs.launchpad.net/git-ubuntu/+bug/1852389>`_.

* Base on what is appropriate; both the deleted version and the currently
  present version may be fine, depending on why the deletion was performed.
* Rich history import won't be affected; it just expects your changelog parent
  to match your rich history base, and that'll generally be true anyway.
* You can't upload the same version that was deleted, so you may need to "jump"
  past that version. Exception: in a stable release, ubuntu1 -> ubuntu2
  (deleted) -> ubuntu1.1 works.
