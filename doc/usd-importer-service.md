USD Importer Service
====================


Service Configuration
---------------------

The usd-importer.service is constructed to run import-source-packages.py
as a userspace service with a watchdog to restart it if it crashes or
hangs.  This assumes git-ubuntu was installed via a snap package, but if
not you'll need to specify the path to the script, for example:

    [Service]
    Type=notify
    ExecStart=/usr/bin/python3 ${HOME}/bin/import-source-packages.py
    ...

A few other parameters in this file can be customized, and so are worth
explanation:


### Restart=always

This forces the service to restart itself on any error, watchdog
event, timeout, signal receipt, or even a normal exit.

This could alternatively be set to "Restart=on-failure" which will cause
it to restart if the watchdog is triggered, or on other failure
situations, but won't restart it in the case of a clean exit code or one
of the signals SIGHUP, SIGINT, SIGTERM or SIGPIPE.


### RestartSec=60

When a failure is encountered, the daemon will pause for this amount of
time before restarting.  One common reason import-source-packages.py can
fail is a Launchpad service interruption.  Pausing for a minute gives
the service time to recover, and avoids imposing excess load on
Launchpad as its doing so.  Reducing this value to a smaller number of
seconds may improve responsiveness in error recovery.


### WatchdogSec=21600

The watchdog will treat the importer as defunct if it has not pinged
system-notify within this period of time.  Some packages can take a
considerable amount of time to process, but 6 hours should allow a
long enough period that there should be few false-positives.  However,
this can be adjusted as needed to improve error messaging.


### Environment=PYTHONUNBUFFERED=1

Since the daemon's process is detached, Python buffers the stdout and
stderr from import-source-packages.py, so messages only show up in
systemd's logs on flushes.  Since we don't want error messages to get
cut off, output buffering is turned off via this environment variable.

c.f. https://stackoverflow.com/questions/107705/disable-output-buffering

If additional environment variables are required they can be appended
here separated by spaces.


Failure Email Configuration
---------------------------

failure-email.sh is run when the importer service has crashed.  You may
wish to set the to/from addresses for testing, and/or customize the mail
content for diagnostic purposes.  This script can be run directly for
testing.

This script is invoked by the usd-importer-failure-email@.service systemd
service when a crash is detected.  You can simulate crashes to test this
behavior (see below).  Like the main service file, by default this comes
configured assuming git-ubuntu was installed via snap, and if not the path
to failure-email.sh will need adjusted, e.g.:

    [Service]
    Type=oneshot
    ExecStart=${HOME}/bin/failure-email.sh %i
    ...

If the path is incorrect the errors will show up in the systemd journal.


Service Installation (Userspace)
--------------------------------

The import-source-packages.py daemon can be run entirely within
userspace, which can be beneficial from a security standpoint.  Here is
how to manually install it to run in userspace:

    ### Database (this is already done in production)
    $ sudo mkdir -p /var/local/git-ubuntu
    $ sudo chown ${USER}:${USER} /var/local/git-ubuntu

    ### Service
    $ cd /snap/git-ubuntu/current/
    $ mkdir -p ${HOME}/.config/systemd/user
    $ cp usd-importer.service ${HOME}/.config/systemd/user/
    $ cp usd-importer-failure-email@.service ${HOME}/.config/systemd/user/
    $ systemctl --user list-unit-files | grep usd
    $ systemctl --user start usd-importer
    $ systemctl --user status usd-importer

Next, enable the service to autostart when the system boots up, and to
run even when the user is not logged in:

    $ systemctl --user enable usd-importer.service
    $ sudo loginctl enable-linger $USER

To restart the service:

    $ systemctl --user daemon-reload
    $ systemctl --user restart usd-importer
    $ systemctl --user status usd-importer

To view the log, use journalctl:

    $ journalctl --reverse --user-unit usd-importer

To watch the log, and observe watchdog notifications in real-time:

    $ journalctl --quiet --follow --user-unit usd-importer

To simulate a crash, send a kill signal:

    $ systemctl --user --signal=SIGKILL kill usd-importer


Service Installation (System-wide)
----------------------------------

usd-importer should run just fine contained in a regular user account,
however if it is desired to run it as a system service, it is possible
to do so, following the (rough) guidelines below.

If the userspace daemon had been installed, first disable it:

    $ systemctl --user stop usd-importer
    $ systemctl --user disable usd-importer

Next install the service file and the daemon itself:

    $ sudo cp ~/path/to/your/usd-importer.service /etc/systemd/system/
    $ sudo chown root:root /etc/systemd/system/usd-importer.service
    $ sudo chmod 644 /etc/systemd/system/usd-importer.service
    $ sudo mkdir /usr/local/lib/usd-importer
    $ sudo cp ~/path/to/your/import-source-packages.py /usr/local/lib/usd-importer/
    $ sudo chown root:root /usr/local/lib/usd-importer/import-source-packages.py
    $ sudo chmod 644 /usr/local/lib/usd-importer/import-source-packages.py

Edit the usd-importer.service file, and set ExecStart:

    ExecStart=/usr/bin/python3 /usr/local/lib/usd-importer/import-source-packages.py

Restart the daemon so the configuration settings take effect:

    $ sudo systemctl daemon-reload

Now verify the system is running properly:

    $ journalctl --unit usd-importer

If running usd-importer as a system service, it's highly recommended to
run as a user other than root.  For guidance on how to do this, see
https://github.com/torfsen/python-systemd-tutorial.
