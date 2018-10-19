"""Run the importer as a service

Separate from importing and pushing individual packages, an importer service
maintains a set of repositories by repeatedly importing them when required.
"""

import collections
import sqlite3
import time


# The 'time' attribute is the publication date, as a timestamp, of the SPPHR
# corresponding to the URL stored in the 'link' attribute.
Timestamp = collections.namedtuple('Timestamp', ['time', 'link'])


class State(object):
    """Hold all persisted importer service state

    State is kept in an sqlite3 database.

    The public interface provides a data model as follows:

    A Timestamp (a namedtuple defined above) is maintained for each of
    ['debian', 'ubuntu'] which lists where we are up to in Launchpad's
    ever-growing list of source package publications for these distributions.
    read_timestamps() and write_timestamps() are used to read and write the
    timestamps.
    """
    LAST_SEEN_DISTROS = frozenset(['debian', 'ubuntu'])

    def __init__(self, db_path):
        self.db = sqlite3.connect(db_path)
        self._init_db(self.db)

    @staticmethod
    def _init_db(db):
        """Make sure the database has the schema defined

        :param sqlite3.Connection db: sqlite3 connection to use
        """
        db.execute('''CREATE TABLE IF NOT EXISTS last_seen_publication (
            distro TEXT PRIMARY KEY,
            timestamp REAL NOT NULL,
            link TEXT
        )
        ''')

    def write_timestamps(self, timestamps):
        """Write timestamp values to data_directory

        This method is symmetrical to read_timestamps().

        :param dict(str, Timestamp) timestamps: the dictionary must contain
            'debian' and 'ubuntu' keys, each of which is a Timestamp
            namedtuple that corresponds to where we are up to in Launchpad
            against that distribution's publication history
        """
        assert set(timestamps.keys()) == self.LAST_SEEN_DISTROS
        for distro in self.LAST_SEEN_DISTROS:
            self.db.execute(
                '''INSERT OR REPLACE INTO last_seen_publication
                    (distro, timestamp, link)
                    VALUES (?, ?, ?)''',
                [distro, timestamps[distro].time, timestamps[distro].link],
            )
        self.db.commit()

    def read_timestamps(self, num_days_ago=1, current_time=None):
        """Read saved timestamp values from data_directory

        This method is symmetrical to write_timestamps().

        :param: int num_days_ago: number of days ago to start iterating
            Launchpad publishes
        :param: float current_time: the "current" time to use for synthesis if
            no timestamps were previously stored. If None, then time.time() is
            used. This option is useful for testing.
        :returns: the timestamp dictionary previously stored with
            write_timestamps(), or, if timestamps were never previously stored,
            a timestamp dictionary synthesized based on current_time and
            num_days_ago and with links set to None
        :rtype: dict(str, Timestamp)
        """
        current_time = current_time or time.time()  # default: now

        cursor = self.db.cursor()
        cursor.execute(
            'SELECT distro, timestamp, link FROM last_seen_publication',
        )
        timestamps = {}
        for distro, _time, link in cursor:
            timestamps[distro] = Timestamp(time=_time, link=link)
        if not timestamps:
            _start = current_time - (num_days_ago * 24 * 60 * 60)
            return {
                distro: Timestamp(time=_start, link=None)
                for distro in self.LAST_SEEN_DISTROS
            }
        return timestamps
