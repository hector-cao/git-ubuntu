import time
from typing import (
    List,
    Set,
    Text,
    Tuple,
)
from smtplib import SMTPHeloError, SMTPServerDisconnected

from gitubuntu.importer_service import ImportRequest

class Mailer(object):
    """Manages email notifications about the usd-importer service status

    usd-importer notifies this object whenever an import event has finished,
    whether successful or failed.  Mailer queues up these events to send
    via email periodically.
    """
    FROM_NAME = 'Ubuntu Git Importer'
    FROM_ADDRESS = 'usd-importer-do-not-mail@canonical.com'

    def __init__(self, smtp, mail_interval_hours=1):
        """Create a new Mailer object wrapping an existing SMTP object

        :param smtplib.SMTP smtp: The configured SMTP object.
        :param int mail_interval_hours: Maximum frequency of email notices.
        """

        # Semi-configurable parameters
        # FIXME: Provide these settings via external configuration
        self.mail_interval_secs = mail_interval_hours * 60 * 60

        # Pretend we sent an email recently.  This parameter will track
        # the last successfully sent mail timestamp.
        self._last_mail_timestamp = time.time()
        self._reset()

        assert smtp
        self._smtp = smtp

    def __del__(self):
        try:
            # If we haven't yet disconnected from the server,
            # do so now, so any pending emails get sent.
            self._smtp.quit()
        except SMTPServerDisconnected:
            # Already disconnected, nothing else needed.
            pass

    def _reset(self) -> None:
        """Clear internal lists of packages for reporting purposes"""
        self._completed_requests = set()
        self._failed_requests = set()

    @staticmethod
    def _format_single_request(request) -> bytes:
        """Describe a single import request for mailing purposes

        :param ImportRequest request: the import request, as returned by
            importer_service.State.get_pending_imports().
        :returns: a human-readable description of the import request.
        :rtype: bytes
        """
        if request.level == request.Level.REIMPORT:
            return "{} (reimport)".format(request.package).encode()
        else:
            return request.package.encode()

    def _format_importer_report(self) -> bytes:
        """Generate text for the email report to send about imports

        :rtype: bytes
        :returns: Detailed status of imported packages.
        """
        msg = b''
        if self._completed_requests:
            msg += b"Successfully imported the following source packages:\n"
            msg += b"\n".join(
                map(self._format_single_request, self._completed_requests)
            )
        msg += b''
        if self._failed_requests:
            msg += b"\nFailed to import the following source packages:\n"
            msg += b"\n".join(
                map(self._format_single_request, self._failed_requests)
            )
        return msg

    def _is_time_to_notify(self, time_func=time.time) -> bool:
        """Calculate if adequate time has passed since the last mail delivery

        :rtype: bool
        :returns: True if the min notice time has elapsed, False otherwise.
        """
        secs_since_last_mail = time_func() - self._last_mail_timestamp
        return secs_since_last_mail > self.mail_interval_secs

    def _send_email(self, to: str, subject: str, message: bytes) -> bool:
        """Invoke sendmail to issue an email message.

        :param str to: The single email address to send the email.
        :param str subject: The subject line for the email.
        :param bytes message: The text body of the email.

        :rtype: bool
        :returns: True if the email was sent, False if it failed to send
            this time but may be worth re-trying later.

        The @message is sent with the provided @subject.

        :raises SMTPRecipientsRefused: See python-smtplib
        :raises SMTPSenderRefused: See python-smtplib
        :raises SMTPDataError: See python-smtplib
        """
        sender = "{} <{}>".format(self.FROM_NAME, self.FROM_ADDRESS)
        body = str.encode("Subject: {}".format(subject)) \
            + b"\n\n" \
            + message
        try:
            self._smtp.connect(self._smtp._host)
            refused = self._smtp.sendmail(sender, [to], body)
        except SMTPHeloError:
            # Might just be temporarily unavailable; worth retrying
            print("error: Mail server didn't reply to our HELO")
            return False
        except:
            # Anything else should be raised further
            raise
        finally:
            self._smtp.quit()

        assert len(refused) == 0
        return True

    def notify(
        self,
        completed_requests: List[ImportRequest],
        failed_requests: List[ImportRequest],
        time_func=time.time,
    ) -> bool:
        """Add packages to the email list, and triggers email if it is time

        :param list(ImportRequest) completed_requests: Successful package
            imports in the form returned by
            importer_service.State.get_pending_imports().
        :param list(ImportRequest) failed_requests: Failed package imports in
            the form returned by importer_service.State.get_pending_imports().

        :rtype: bool
        :returns: True if an email was actually sent, False otherwise.

        This routine allows adding to the list of processed packages,
        for both successful and failed imports, via @imported_srcpkgs
        and @failed_srcpkgs respectfully.  Emails are sent only once
        the mail notification interval has elapsed; package notifications
        will be queued until this time.

        :raises SMTPRecipientsRefused: See python-smtplib
        :raises SMTPSenderRefused: See python-smtplib
        :raises SMTPDataError: See python-smtplib
        """
        self._completed_requests |= set(completed_requests)
        self._failed_requests |= set(failed_requests)

        if not self._is_time_to_notify(time_func):
            return False

        msg = self._format_importer_report()
        if msg is None:
            return False

        num_failures = len(self._failed_requests)
        if (num_failures > 0):
            subject = "Importer report ({} failures)".format(num_failures)
        else:
            subject = "Importer report"

        if not self._send_email(
            to='usd-import-announce@lists.canonical.com',
            subject=subject,
            message=msg):
            # We could not send an email for some reason, but since an
            # exception was not raised it may not be fatal, so just exit
            # without resetting the package list, and we'll try again
            # for the next notification.
            return False

        # Since the email was successfully sent, reset for the next email
        self._last_mail_timestamp = time_func()
        self._reset()
        return True
