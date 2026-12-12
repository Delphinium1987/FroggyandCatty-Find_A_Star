"""Background reader shared by all cross-night tabs on a viewer server."""

import json
import logging
import sqlite3
import time
import zlib
from contextlib import closing
from threading import Event, Lock, Thread

import link_db

_FIELDS = f"""{link_db.QUEUE_FIELDS},{link_db.QUEUE_OBSERVATIONS},
    l.orbit_result,l.evidence,
    (SELECT json_group_array(run) FROM run_links m WHERE m.linkage_id=l.linkage_id) runs"""


def _latest_revision(db):
    return db.execute("SELECT coalesce(max(revision),0) FROM linkage_changes").fetchone()[0]


class LinkagePreload:
    """Read each fit once, keeping queue fields separate from compressed evidence."""

    def __init__(self):
        self._lock = Lock()
        self._stop = Event()
        self._thread = None
        self._cache = None
        self._revision = None
        self._loaded = 0
        self._total = 0
        self._state = "idle"
        self._retry_at = 0

    def close(self):
        self._stop.set()
        with self._lock:
            worker = self._thread
        if worker:
            worker.join()
        with self._lock:
            if self._cache is not None:
                self._cache.close()
                self._cache = None

    def progress(self):
        with self._lock:
            return dict(state=self._state, loaded=min(self._loaded,self._total), total=self._total)

    def request(self, db, total):
        revision = _latest_revision(db)
        with self._lock:
            stale = self._revision is None or revision > self._revision
            if stale and not self._stop.is_set() and self._state != "loading" and time.monotonic() >= self._retry_at:
                self._state = "loading"
                self._total = total
                self._thread = Thread(target=self._load, name="linkage-preload", daemon=True)
                self._thread.start()
        return self.progress()

    def _load(self):
        try:
            with closing(link_db.connect()) as db:
                db.execute(link_db.OVERVIEW_MMAP)
                if self._revision is None:
                    self._initial_load(db)
                while not self._stop.is_set():
                    revision = _latest_revision(db)
                    if revision == self._revision:
                        break
                    self._changes(db, revision)
                with self._lock:
                    self._state = "closed" if self._stop.is_set() else "ready"
                    self._total = self._loaded
        except Exception:
            logging.exception("Could not preload linkage records")
            with self._lock:
                self._state = "error"
                self._retry_at = time.monotonic() + 30
                self._revision = None
                self._loaded = 0
                if self._cache is not None:
                    self._cache.close()
                    self._cache = None

    def _initial_load(self, db):
        # An unnamed SQLite database spills to a private temporary file above
        # the page-cache budget, and is removed when the viewer closes.
        self._cache = sqlite3.connect("", check_same_thread=False)
        self._cache.row_factory = sqlite3.Row
        self._cache.execute("PRAGMA cache_size=-131072")
        self._cache.execute("""CREATE TABLE records(
            linkage_id TEXT PRIMARY KEY, precovered INTEGER, sources TEXT,
            nights TEXT, image_nights TEXT, orbit_result BLOB, evidence BLOB)""")
        self._cache.execute("""CREATE TABLE queue(
            linkage_id TEXT, status TEXT, n_nights INTEGER, n_obs INTEGER, arc_days REAL, rms REAL,
            updated TEXT, run TEXT, PRIMARY KEY(linkage_id,run)) WITHOUT ROWID""")
        start = _latest_revision(db)
        cursor = db.execute("SELECT min(rowid) FROM linkages").fetchone()[0]
        # Each batch finishes its read transaction before compression so the
        # long scan cannot pin a WAL snapshot while the survey is writing.
        while cursor is not None and not self._stop.is_set():
            rows = db.execute(f"""SELECT l.rowid,{_FIELDS}
                FROM linkages l WHERE l.rowid>=? ORDER BY l.rowid LIMIT 256""",
                (cursor,)).fetchall()
            if not rows:
                break
            cursor = rows[-1][0] + 1
            self._store(rows)
            if len(rows) < 256:
                break
        for name, order in link_db.SORTS.items():
            if self._stop.is_set():
                return
            keys = order.replace("l.", "")
            self._cache.execute(f"CREATE INDEX sort_{name} ON queue(run,{keys},linkage_id,status,n_nights)")
        with self._lock:
            self._revision = start

    def _changes(self, db, revision):
        cursor = self._revision
        while cursor < revision and not self._stop.is_set():
            rows = db.execute(f"""SELECT c.revision,{_FIELDS},c.linkage_id AS changed_id
                FROM linkage_changes c LEFT JOIN linkages l USING(linkage_id)
                WHERE c.revision>? AND c.revision<=? ORDER BY c.revision LIMIT 256""",
                (cursor,revision)).fetchall()
            if not rows:
                break
            cursor = rows[-1][0]
            self._store(rows, changed=True)
        with self._lock:
            self._revision = revision

    def _store(self, rows, *, changed=False):
        records, queue, removed = [], [], []
        for row in rows:
            if row["linkage_id"] is None:
                removed.append((row["changed_id"],))
                continue
            orbit = zlib.compress(row["orbit_result"].encode(), 1)
            evidence = zlib.compress(row["evidence"].encode(), 1) if row["evidence"] else None
            records.append((row["linkage_id"], row["precovered"], row["sources"], row["nights"],
                            row["image_nights"], orbit, evidence))
            # Share the large payload between the global queue and its owning batches.
            for run in ["", *json.loads(row["runs"])]:
                queue.append((row["linkage_id"], row["status"], row["n_nights"], row["n_obs"],
                              row["arc_days"], row["rms"], row["updated"], run))
        with self._lock, self._cache:
            if changed:
                self._cache.executemany("DELETE FROM queue WHERE linkage_id=?",
                                        ((row["changed_id"],) for row in rows))
            self._cache.executemany("DELETE FROM records WHERE linkage_id=?", removed)
            self._cache.executemany("INSERT OR REPLACE INTO records VALUES(?,?,?,?,?,?,?)", records)
            self._cache.executemany("INSERT OR REPLACE INTO queue VALUES(?,?,?,?,?,?,?,?)", queue)
            if changed:
                self._loaded = self._cache.execute("SELECT count(*) FROM records").fetchone()[0]
            else:
                self._loaded += len(records)

    def _read(self, db, sql, params):
        # A concurrent writer or a reader with an older WAL snapshot must use
        # that snapshot directly until the cached records match it exactly.
        revision = _latest_revision(db)
        with self._lock:
            if self._state != "ready" or self._revision != revision or self._cache is None:
                return None
            return self._cache.execute(sql, params).fetchall()

    def ordered_ids(self, db, run, sort, status, limit, offset):
        sql = "SELECT l.linkage_id FROM queue l WHERE l.run=?"
        params = [run or ""]
        if status != "all":
            stage = "l.status"
            if run:
                config = db.execute("SELECT config FROM link_runs WHERE name=?", (run,)).fetchone()
                stage = link_db._queue_stage("?")
                params.append(json.loads(config[0]).get("min_nights",2))
            values = link_db.STATUS_GROUPS[status]
            sql += " AND " + stage + " IN (" + ",".join("?" for _ in values) + ")"
            params.extend(values)
        sql += " ORDER BY " + link_db.SORTS[sort] + ",l.linkage_id LIMIT ? OFFSET ?"
        rows = self._read(db, sql, (*params,limit,offset))
        return [row[0] for row in rows] if rows is not None else None

    def record(self, db, gid):
        rows = self._read(db, f"""SELECT {link_db.QUEUE_FIELDS},orbit_result,evidence
            FROM queue l JOIN records USING(linkage_id) WHERE l.linkage_id=? AND l.run=''""", (gid,))
        if not rows:
            return None
        result = dict(rows[0])
        result["orbit_result"] = zlib.decompress(result["orbit_result"])
        if result["evidence"]:
            result["evidence"] = zlib.decompress(result["evidence"])
        return result

    def summaries(self, db, ids):
        slots = ",".join("?" for _ in ids)
        rows = self._read(db, f"""SELECT linkage_id,precovered,sources,nights,image_nights
            FROM records WHERE linkage_id IN ({slots})""", ids)
        return rows if rows is not None and len(rows) == len(ids) else None
