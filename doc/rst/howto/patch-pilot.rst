Patch Pilot Git Ubuntu Tips
===========================

Contributors can propose source package updates in a number of different
ways within the
`Patch Pilot Program <https://discourse.ubuntu.com/t/ubuntu-patch-pilots/37705>`,
such as traditional debdiffs and
`git-ubuntu <https://canonical-git-ubuntu.readthedocs-hosted.com/en/latest/>`
merge proposals.  This document serves to answer specific technical
questions regarding the latter.


How do I handle Patch Pilot contributions that use git-ubuntu?
--------------------------------------------------------------

The following is a typical workflow for handling a git-ubuntu-based
contribution::

 1. `Install git-ubuntu <https://git.launchpad.net/git-ubuntu/tree/doc/README.md>`
 2. Clone the source package's official git-ubuntu repo
 3. Add the contributor's remote tracking branch branch to the checkout
 4. Review the branch
 5. Build the proposed source package
 6. Run autopkgtests

These steps are described in the sections below.


How do I checkout the source package's official git-ubuntu repo?
----------------------------------------------------------------

    $ git ubuntu clone <package> [dir-name]

For example, for a contribution to dovecot, you might run:

    $ git ubuntu clone dovecot dovecot-gu


How do I add remote tracking branches to a git-ubuntu checkout?
---------------------------------------------------------------

In order to review the sponsoree's changes, you'll want to add their
Launchpad username to your local checkout:

    $ git ubuntu remote add <sponsoree>
    $ git checkout "<sponsoree>/<branch_name>" -b "<branch_name>"



How can I convert a debdiff contribution into a git-ubuntu branch?
------------------------------------------------------------------

How do I deal with git-based contributions not in git-ubuntu?
-------------------------------------------------------------


What is the "empty directories" quirk and how do I handle it?
-------------------------------------------------------------

How do I build a git-ubuntu source package branch for uploading?
----------------------------------------------------------------

Assuming you have the branch checked out that you want to build, and are
running inside an Ubuntu release matching the MP's release (e.g. in an
LXC container), here is one way to build the source package from the
branch:

    $ install-build-deps
    $ git ubuntu export-orig [--for-merge]
    $ upload_args=$(git ubuntu prepare-upload args)
    $ debuild --no-lintian -S -uc -us ${upload_args}

Following this workflow, with use of prepare-upload, the rich history
in the git commit log will be preserved and shared with other packagers,
and the merge proposal will get marked merged automatically.

The `install-build-deps` script can be found in the ubuntu-helpers repository, or
you can download it directly from:

    https://git.launchpad.net/~ubuntu-server/+git/ubuntu-helpers/plain/bryce/install-build-deps

This calculates the build requirements using the debian/control file in
the current directory tree.  This is more reliable than using
`apt-get build-dep <package>` when the changes you're reviewing have
some package dependency changes, such as when merging a new upstream
package.


How do I run autopkgtests against a git-ubuntu branch?
------------------------------------------------------

Here's a workflow snippet to toss the changes into a PPA and run tests
on that:

    $ ppa="ppa:<username>/<package>-review-lp<num>"
    $ ppa create ${ppa}
    $ dput ${ppa} <source-changes-file>
    $ ppa wait ${ppa}
    $ ppa tests ${ppa}

The last command will print clickable links to trigger the corresponding
autopkgtests.  When triggering them, keep in mind not all architectures
may be available in the PPA build.

If someone has already provided a PPA with a successfully built package,
you can skip most of that and just run the last command.  If another
pilot has already run the tests, then that'll print the results.

Since autopkgtests can take a while to run, you may want to consider
triggering them and then handing off the remainder of the review to the
next patch pilot.


What to do when prepare-upload takes too long?
----------------------------------------------

How do I close someone's git-ubuntu MP?
---------------------------------------

Where can I get more detailed information about the Patch Pilot program?
------------------------------------------------------------------------

https://wiki.ubuntu.com/ReviewersTeam/KnowledgeBase

https://discourse.ubuntu.com/t/ubuntu-patch-pilots/37705

Where can I get more detailed information about git-ubuntu?
-----------------------------------------------------------

The `official documentation for git-ubuntu
<https://canonical-git-ubuntu.readthedocs-hosted.com/en/latest/>` is
hosted on Read-The-Docs, and its codebase can be found in
`git-ubuntu's Launchpad site <https://launchpad.net/git-ubuntu>`.
