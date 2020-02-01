from typing import List

import pytest
import unittest.mock

from gitubuntu.mailer import Mailer

class SMTPMock:
    """Stand-in for the python-smtplib SMTP object

    Pretends to receive messages to be sent through e-mail, but does not
    deliver them.  The messages are instead held in an internal queue for
    test verification.
    """
    def __init__(self, host='', port=0):
        """Accept host and port args like SMTP does, but do nothing with them"""
        self.sent_emails = []
        if host != '':
            # Pretend to automatically connect, like SMTP does
            self.status = 'connected'
            self._host = host
        else:
            self._host = None
            self.status = 'disconnected'

    def sendmail(self, sender: str, recipients: List[str], body: str) -> dict:
        """Mocks the call to send a message body from sender to one or more recipients

        :param str sender: From address for the sender of the email.
        :param list recipients: List of email addresses who will receive the email.
        :param str body: The text of the email message.

        :rtype: dict
        :returns: Empty dict (to indicate success).
        """
        message = "From: {}".format(sender)
        message += "To: {}".format(', '.join(recipients))
        message += "\n{}".format(body)
        self.sent_emails.append(message)
        return {}

    def connect(self, host='localhost'):
        if host:
            self.status = 'connected'
            self._host = host

    def quit(self):
        self.status = 'disconnected'

@pytest.fixture
def smtp_connection():
    """A pretend sendmail service"""
    return SMTPMock('localhost')

def test_create(smtp_connection):
    """Check basic object creation

    :param smtp_connection: A fixture providing an object able to
        receive a sendmail() method call.
    """
    mailer = Mailer(smtp_connection)
    assert mailer
    assert len(mailer._imported_srcpkgs) == 0
    assert smtp_connection.status == 'connected'

def test_quit(smtp_connection):
    def inner_scope():
        mailer = Mailer(smtp_connection)

    assert smtp_connection.status == 'connected'
    inner_scope()
    assert smtp_connection.status == 'disconnected'

@pytest.mark.parametrize('imported,failed', [
    (set(['a', 'b']), None),
    (None,            set('c')),
    (set(['a', 'b']), set('c')),
])
def test_reset(smtp_connection, imported, failed):
    """Check that mailer's internal data tracking is resettable

    :param smtp_connection: A fixture providing an object able to
        receive a sendmail() method call.
    """
    mailer = Mailer(smtp_connection)

    mailer._imported_srcpkgs = imported
    mailer._failed_srcpkgs = failed
    mailer._reset()
    assert mailer._imported_srcpkgs == set([])
    assert mailer._failed_srcpkgs == set([])

@pytest.mark.parametrize('imported, failed, output_strings', [
    (set(['a', 'b', 'ç']),    None, set(['Successfully imported', 'a', 'b', 'ç'])),
    (set(['a', 'b', 'ç']), set([]), set(['Successfully imported', 'a', 'b', 'ç'])),
    (None,    set(['a', 'b', 'ç']), set(['Failed to import', 'a', 'b', 'ç'])),
    (set([]), set(['a', 'b', 'ç']), set(['Failed to import', 'a', 'b', 'ç'])),
    (None,    set(['a', 'b', 'ç']), set(['Failed to import', 'a', 'b', 'ç'])),
])
def test_format_importer_report(smtp_connection, imported, failed, output_strings):
    """Check that mailer generates message with correct elements in body

    :param smtp_connection: A fixture providing an object able to
        receive a sendmail() method call.
    :param set imported: Packages that succeeded importation.
    :param set failed: Packages that failed importation.
    :param set output_strings: Strings to expect in the email body for the report.
    """
    mailer = Mailer(smtp_connection)

    msg = mailer._format_importer_report()
    assert msg == b''

    mailer._imported_srcpkgs = imported
    mailer._failed_srcpkgs = failed
    msg = mailer._format_importer_report().decode('utf-8')
    for s in output_strings:
        assert s in msg

@pytest.mark.parametrize('interval, elapsed, is_time_to_notify', [
    (1,     0, False),
    (100,   0, False),
    (100,   1, False),
    (100,  42, False),
    (100,  99, False),
    (100, 100, True),
    (100, 101, True),
    (100, 142, True),
    (200, 142, False),
])
def test__is_time_to_notify(smtp_connection, interval, elapsed, is_time_to_notify):
    """Check that mailer triggers message delivery after appropriate delay

    :param smtp_connection: A fixture providing an object able to
        receive a sendmail() method call.
    :param int interval: Minimum time (in seconds) between email notices.
    :param int elapsed: Amount of time that has passed (in seconds)
        since last notification.
    :param bool is_time_to_notify: Expected decision if notification
        should be sent.
    """
    mailer = Mailer(smtp_connection)
    mailer.mail_interval_secs = interval
    def _static_time():
        return interval + 2

    assert not mailer._is_time_to_notify(time_func=_static_time)

    mailer._last_mail_timestamp = _static_time() - elapsed - 1
    assert mailer._is_time_to_notify(time_func=_static_time) == is_time_to_notify

def test__send_email(smtp_connection):
    """Check that mailer's internal functionality is able to deliver emails

    :param smtp_connection: A fixture providing an object able to
        receive a sendmail() method call.
    """
    mailer = Mailer(smtp_connection)

    assert mailer._send_email(to="nobody@nowhere.com", subject="Test", message=b"Test")

def test_notify(smtp_connection):
    """Check that notification emails are delivered to the mail program

    :param smtp_connection: A fixture providing an object able to
        receive a sendmail() method call.
    """
    mailer = Mailer(smtp_connection)
    def _static_time():
        return mailer.mail_interval_secs + 2

    # Force time until notification to expired
    mailer._last_mail_timestamp = _static_time() - (mailer.mail_interval_secs + 1)

    assert mailer.notify(['a', 'b'], ['c'], time_func=_static_time)
    assert len(smtp_connection.sent_emails) == 1
