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

    A list of outstanding "package import requests" is maintained. Requests are
    added using request_imports(). Each request is identified by a
    (source_package_name, timestamp) tuple. The timestamp nominally identifies
    the time the request was made. The request is treated as fulfilled when a
    package import has been completed and pushed to Launchpad and that import
    began after the request timestamp; this event is notified to this class
    using mark_import_outcomes(). If a request is made while an import is in
    progress, the request timestamp will be after the time the import began.
    Completion of the in progress import will not fulfil the request; an
    additional import run will be needed.

    Each package import request additionally has a status and a priority.

    The status is one of ['needed', 'done', 'error', 'superseded', 'running'].
    'done' means done successfully. If an import fails, the status will change
    to 'error'. 'done' and 'superseded' are not expected to be seen outside the
    implementation since 'superseded' and 'done' entries are removed
    automatically. These statuses exist to make the logic easier to follow
    during development, debugging and testing.

    A package import request is considered 'superseded' if a request with a
    higher timestamp exists for the same source package name. This includes
    running requests, which means that it is possible for a package import
    request to be running but have vanished from the database because it has
    been superseded by a newer one.

    The priority is an integer (low value means high priority) that can be used
    to order requests so that manual requests can be made that are prioritised
    over regular ones.
    """
    # Implementation details:

    # The request table is kept normalized before a commit with private method
    # State._normalize(), which detects and removes 'superseded' and 'done'
    # requests. If the database is committed without normalization then query
    # method results are undefined. Responsibility for keeping the database
    # committed normalized rests with this class. It is a bug in this class if
    # there exists any set of public method calls that results in changes
    # having been committed to the database without normalization.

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
        db.execute('''CREATE TABLE IF NOT EXISTS request (
            srcpkg TEXT NOT NULL,
            timestamp REAL NOT NULL,
            status TEXT NOT NULL DEFAULT 'needed',
            priority INTEGER NOT NULL,
            PRIMARY KEY (srcpkg, timestamp)
        )''')

    def _dump_request(self):
        """Return the contents of the request table as a frozenset of tuples

        This is useful for testing.

        :returns: a set of tuples where the tuple is ordered the same as the
            request table definition.
        :rtype: set(tuple(str, float, str, int))
        """
        cursor = self.db.cursor()
        # I wouldn't normally use * in case the column definition changes, but
        # in this case this method is defined to be identical to the table
        # definition and we will detect any mismatch by tests failing, so I
        # think in this case it makes sense.
        cursor.execute('SELECT * FROM request')
        return frozenset([tuple(row) for row in cursor.fetchall()])

    @staticmethod
    def _mark_superseded(db, assert_no_action=False):
        """Mark superseded request table rows as status='superseded'

        :param sqlite3.Connection db: sqlite3 connection to use
        :param bool assert_no_action: if True, assert that no changes were
            needed
        """
        cursor = db.cursor()
        # This SQL statement is a little obtuse but does exactly what we want:
        # mark superseded requests as superseded. The meat is in the outer
        # join. By joining to ourselves on srcpkg=srcpkg and timestamp <
        # timestamp, we end up with every element of request on the left and
        # something on the right only when there exists a higher timestamp. By
        # WHERE NOT NULL on that, we eliminate rows where the request (on the
        # left) has a higher timestamp (ie. it isn't superseded). What's left
        # (on the left) are requests that have been superseded. This result is
        # then fed to INSERT OR REPLACE but with the status changed to
        # 'superseded'. In practice every attempted "INSERT" will conflict and
        # be resolved with "REPLACE" (thanks to the primary key). This has the
        # effect of changing all the rows that are superseded to having status
        # set to 'superseded'.
        cursor.execute("""
        INSERT OR REPLACE INTO request (srcpkg, timestamp, status, priority)
            SELECT
                req_left.srcpkg, req_left.timestamp, 'superseded',
                    req_left.priority
                FROM request AS req_left LEFT OUTER JOIN request AS req_right
                ON req_left.srcpkg = req_right.srcpkg AND
                    req_left.timestamp < req_right.timestamp
                WHERE req_right.timestamp IS NOT NULL
        """)
        assert not assert_no_action or not cursor.rowcount

    @staticmethod
    def _delete_superseded(db, assert_no_action=False):
        """Delete request table rows marked status='superseded'

        :param sqlite3.Connection db: sqlite3 connection to use
        :param bool assert_no_action: if True, assert that no changes were
            needed
        """
        cursor = db.cursor()
        cursor.execute("DELETE FROM request WHERE status='superseded'")
        assert not assert_no_action or not cursor.rowcount

    @staticmethod
    def _delete_done(db, assert_no_action=False):
        """Delete request table rows marked status='done'

        status='done' applies only to successfully completed requests; requests
        that failed are marked status='error'.

        :param sqlite3.Connection db: sqlite3 connection to use
        :param bool assert_no_action: if True, assert that no changes were
            needed
        """
        cursor = db.cursor()
        cursor.execute("DELETE FROM request WHERE status='done'")
        assert not assert_no_action or not cursor.rowcount

    @classmethod
    def _normalize(cls, db, assert_no_action=False):
        """Normalize the database according to the defined normalization rules

        Normalization rules are defined in the docstring for this class.

        This method does not commit the changes. A database commit after all
        required changes are made is the caller's responsibility.

        :param sqlite3.Connection db: sqlite3 connection to use
        :param bool assert_no_action: if True, assert that no changes were
            needed
        """
        cls._mark_superseded(db=db, assert_no_action=assert_no_action)
        cls._delete_superseded(db=db, assert_no_action=assert_no_action)
        cls._delete_done(db=db, assert_no_action=assert_no_action)

    def write_timestamps(self, timestamps, _commit=True):
        """Write timestamp values to data_directory

        This method is symmetrical to read_timestamps().

        :param dict(str, Timestamp) timestamps: the dictionary must contain
            'debian' and 'ubuntu' keys, each of which is a Timestamp
            namedtuple that corresponds to where we are up to in Launchpad
            against that distribution's publication history
        :param bool _commit: if True (the default), commit before returning. If
            False, then committing the database is the caller's reponsibility.
            No public API is provided for this, which means that this parameter
            is effectively for internal use only.
        """
        assert set(timestamps.keys()) == self.LAST_SEEN_DISTROS
        for distro in self.LAST_SEEN_DISTROS:
            self.db.execute(
                '''INSERT OR REPLACE INTO last_seen_publication
                    (distro, timestamp, link)
                    VALUES (?, ?, ?)''',
                [distro, timestamps[distro].time, timestamps[distro].link],
            )
        if _commit:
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

    def request_imports(
            self,
            pkgnames,
            timestamps=None,
            priority=20,
            request_time=None
        ):
        """Add package import requests to the needed import list

        :param iterable(str) pkgnames: source package names to import
        :param dict(str, Timestamp) timestamps: timestamps with which to update
            the last_seen_publication table
        :param int priority: the request priority (lower integer = higher
            priority)
        :param float request_time: the reckoning time of the request

        If timestamps is provided, then a call to write_timestamps is made and
        committed atomically at the same time as the request table update. This
        is useful when catching up new package import requests against new
        Launchpad publications. It is not expected to be used for ad-hoc
        package import requests.

        If request_time is provided then the time provided is noted as the time
        of the request instead of acquiring it using time.time(). This is
        useful for testing.
        """
        # Implementation detail: the state database is committed before this
        # method returns.

        request_time = request_time or time.time()  # default: now
        self.db.executemany(
            '''INSERT OR REPLACE INTO request
                (srcpkg, priority, timestamp)
                VALUES (?, ?, ?)''',
            [(pkg, priority, request_time) for pkg in pkgnames]
        )
        self._normalize(self.db)
        if timestamps:
            self.write_timestamps(timestamps, _commit=False)
        self.db.commit()

    def get_pending_imports(self):
        """Return a sequence of source package names that are pending import

        Source package names are returned in order of priority.

        :rtype: sequence(str)
        """
        cursor = self.db.cursor()
        cursor.execute("""SELECT srcpkg
            FROM request
            WHERE status = 'needed'
            ORDER BY priority
        """)
        return [pkg for (pkg,) in cursor]

    def mark_running(self, pkgs):
        """Mark packages as being imported

        Change the status to 'running' for each of the listed packages. This
        list must be the set or a subset of packages listed by a previous call
        to get_pending_imports() given.

        :param sequence(str) pkgs: packages to mark as running
        """
        # Implementation detail: the state database is committed before this
        # method returns.

        self.db.executemany(
            "UPDATE request SET status='running' WHERE srcpkg=?",
            ((pkg,) for pkg in pkgs),
        )
        self._normalize(self.db)
        self.db.commit()

    def unmark_running(self):
        """Mark packages marked as running as failed

        Change the status to 'error' for every package that is currently listed
        as running. This can be used, for example, on restart, where we know
        that there are no packages running so they must all have failed.
        """

        self.db.execute(
            "UPDATE request SET status='error' WHERE status='running'"
        )
        self._normalize(self.db)
        self.db.commit()

    def mark_import_outcomes(
            self,
            reckoning_time,
            completed_pkgs,
            failed_pkgs
        ):
        """Mark some package import requests as complete

        :param float reckoning_time: a time prior to the time the imports
            began. Only requests whose timestamps are before this time are
            considered to have been completed by the report made by this method
            call.
        :param sequence(completed_pkgs): source package names whose imports
            have completed successfully.
        :param sequence(failed_pkgs): source package names whose imports
            failed.
        """
        # Implementation detail: the state database is committed before this
        # method returns.

        self.db.executemany(
            """UPDATE request
                SET status='done'
                WHERE srcpkg=? AND timestamp < ?""",
            [(pkg, reckoning_time) for pkg in completed_pkgs],
        )
        self.db.executemany(
            """UPDATE request
                SET status='error'
                WHERE srcpkg=? AND timestamp < ?""",
            [(pkg, reckoning_time) for pkg in failed_pkgs],
        )
        self._normalize(self.db)
        self.db.commit()
