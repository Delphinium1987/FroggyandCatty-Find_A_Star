"""Durable, globally deduplicated blind-search reservations and review history."""

import json
import math
import sqlite3
from contextlib import contextmanager
from pathlib import Path

import store


LEGACY = "__legacy__"
STATUSES = ("reserved", "ready", "reviewed", "unusable")
PIXEL_DEG = 0.25 / 3600


def _radius(size):
    if type(size) is not int or not 32 <= size <= 2048:
        raise ValueError("Invalid PS1 cutout size")
    # Circumscribed circle plus a pixel for cutout-centre rounding in fitscut.
    return (math.sqrt(2) * size / 2 + 1) * PIXEL_DEG


def _coords(ra, dec):
    if not (0 <= ra < 360 and -90 <= dec <= 90):
        raise ValueError("Invalid ICRS search centre")


def _distance(ra, dec, other_ra, other_dec):
    a = math.sin(math.radians(other_dec - dec) / 2) ** 2
    b = math.sin(math.radians(other_ra - ra) / 2) ** 2
    s = a + math.cos(math.radians(dec)) * math.cos(math.radians(other_dec)) * b
    return math.degrees(2 * math.asin(math.sqrt(max(0, min(1, s)))))


def position(index, size=256):
    """Fixed grid in J2000 ecliptic coordinates. Eight adjacent fields per sector.

    The first ring follows the ecliptic. Further rings alternate north/south.
    Adjacent tiles have more than one cutout diagonal of separation, including
    the wrap at longitude 360 degrees. The sectors distribute runs in longitude.
    """
    if type(index) is not int or index < 0:
        raise ValueError("Invalid tile index")
    pitch = max(0.04, _radius(size) * 2.10)
    offset = index
    ring = 0
    while True:
        lat = ((ring + 1) // 2) * pitch * (1 if ring % 2 else -1)
        if abs(lat) > 10:
            raise IndexError("Exhausted the ten-degree blind ecliptic search band")
        blocks = math.floor(360 * math.cos(math.radians(lat)) / (pitch * 48 * 8))
        count = blocks * 48 * 8
        if offset < count:
            break
        offset -= count
        ring += 1
    within, slot = divmod(offset, 8)
    block, sector = divmod(within, 48)
    ordinal = (sector * 17 % 48) * (blocks * 8) + block * 8 + slot
    lon = math.radians((180 + ordinal * 360 / count) % 360)
    lat, obliquity = math.radians(lat), math.radians(23.439291111)
    x = math.cos(lat) * math.cos(lon)
    y = math.cos(lat) * math.sin(lon)
    z = math.sin(lat)
    y, z = y * math.cos(obliquity) - z * math.sin(obliquity), y * math.sin(obliquity) + z * math.cos(obliquity)
    return round(math.degrees(math.atan2(y, x)) % 360, 8) % 360, round(math.degrees(math.asin(z)), 8)


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _exposures(frames):
    """Exposure keys survive regrouping, cutout resizing, and skycell boundaries."""
    entries = []
    for f in frames:
        name = f.get("filename") or f.get("exposure") or f.get("shortname")
        if not name:
            raise ValueError("Exposure missing archive name")
        epoch = float(f["mjd"])
        if not math.isfinite(epoch):
            raise ValueError("Invalid exposure epoch")
        entries.append((name.rsplit("/", 1)[-1], str(f["filter"]), epoch))
    return entries


def _same_epoch(mjd1, mjd2):
    seconds = abs(mjd1 - mjd2) * 86400
    # Around a skycell boundary the same physical exposure can have a UTC
    # filename in one cell and a TAI filename in its neighbor. These are the
    # TAI−UTC offsets (seconds) for the historical PS1 observations.
    mjd = min(mjd1, mjd2)
    offset = 33 + sum(mjd >= threshold for threshold in (54832, 56109, 57204, 57754))
    return seconds <= 2 or abs(seconds - offset) <= 2


def _actual(group):
    keys = ("id", "filename", "exposure", "shortname", "mjd", "filter", "utc", "jd_utc",
            "mjd_obs", "timesys", "exptime", "valid_fraction", "source_url")
    return [{k: f[k] for k in keys if k in f} for f in group["frames"]]


class Ledger:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None else store.DATA / "search-ledger.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, timeout=60, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript("""
        CREATE TABLE IF NOT EXISTS cursors(campaign TEXT PRIMARY KEY, next_index INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS searches(
            gid TEXT PRIMARY KEY, campaign TEXT NOT NULL, tile_index INTEGER,
            ra REAL NOT NULL, dec REAL NOT NULL, radius_deg REAL NOT NULL, size INTEGER NOT NULL,
            skycell TEXT NOT NULL, night TEXT NOT NULL, role TEXT NOT NULL, sequence TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('reserved','ready','reviewed','unusable')),
            detail TEXT NOT NULL, actual_frames TEXT NOT NULL, candidate_count INTEGER,
            review TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS sky_dec ON searches(dec);
        CREATE INDEX IF NOT EXISTS campaign_status ON searches(campaign,status);
        CREATE INDEX IF NOT EXISTS reviewed_candidates ON searches(gid) WHERE status='reviewed' AND candidate_count>0;
        CREATE UNIQUE INDEX IF NOT EXISTS one_active_tile ON searches(campaign,tile_index)
            WHERE tile_index IS NOT NULL AND status <> 'unusable';
        CREATE TABLE IF NOT EXISTS exposures(
            gid TEXT NOT NULL REFERENCES searches(gid), name TEXT NOT NULL,
            band TEXT NOT NULL, mjd REAL NOT NULL, PRIMARY KEY (gid,name)
        );
        CREATE TABLE IF NOT EXISTS review_queue(
            gid TEXT PRIMARY KEY REFERENCES searches(gid), screen_id TEXT NOT NULL,
            tracks INTEGER NOT NULL CHECK(tracks > 0), queued_at TEXT NOT NULL, finished_at TEXT
        );
        CREATE INDEX IF NOT EXISTS pending_reviews ON review_queue(queued_at,gid) WHERE finished_at IS NULL;
        """)

    def close(self):
        self.conn.close()

    @contextmanager
    def _write(self):
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.conn.commit()
        except BaseException:
            self.conn.rollback()
            raise

    def take_index(self, campaign):
        """Advance the discovery cursor without issuing a duplicate index on restart."""
        if not campaign or campaign == LEGACY:
            raise ValueError("Invalid campaign")
        with self._write():
            self.conn.execute("INSERT OR IGNORE INTO cursors VALUES(?,0)", (campaign,))
            index = self.conn.execute("SELECT next_index FROM cursors WHERE campaign=?", (campaign,)).fetchone()[0]
            self.conn.execute("UPDATE cursors SET next_index=next_index+1 WHERE campaign=?", (campaign,))
        return index

    def continue_grid(self, campaign, size):
        """Start a new batch after the furthest visited tile of a matching grid."""
        with self._write():
            self.conn.execute("""
                INSERT OR IGNORE INTO cursors(campaign,next_index)
                SELECT ?,COALESCE(MAX(c.next_index),0) FROM cursors c
                WHERE EXISTS (SELECT 1 FROM searches s
                              WHERE s.campaign=c.campaign AND s.size=? AND s.tile_index IS NOT NULL)
                """, (campaign, size))

    def _neighbors(self, ra, dec, size, include_unusable):
        _coords(ra, dec)
        radius = _radius(size)
        bound = radius + _radius(2048)
        rows = self.conn.execute(
            "SELECT gid,ra,dec,radius_deg,status FROM searches WHERE dec BETWEEN ? AND ?",
            (dec - bound, dec + bound))
        return [r for r in rows if (include_unusable or r["status"] != "unusable")
                and _distance(ra, dec, r["ra"], r["dec"]) <= radius + r["radius_deg"]]

    def occupied(self, ra, dec, size):
        """Conservatively exclude an intersecting existing search at any epoch."""
        return bool(self._neighbors(ra, dec, size, False))

    def seen_sequence(self, sequence, size):
        """Has an overlapping tile reserved/used any of these exposures?"""
        entries = _exposures(sequence["frames"])
        for row in self._neighbors(sequence["ra"], sequence["dec"], size, True):
            saved = self.conn.execute("SELECT name,band,mjd FROM exposures WHERE gid=?", (row["gid"],))
            for old in saved:
                for name, band, epoch in entries:
                    if name == old["name"]:
                        return True
                    if band == old["band"] and _same_epoch(old["mjd"], epoch):
                        return True
        return False

    def _insert(self, gid, campaign, index, sequence, size, role, status):
        now = store.now()
        self.conn.execute("""
            INSERT INTO searches(gid,campaign,tile_index,ra,dec,radius_deg,size,skycell,night,
                role,sequence,status,detail,actual_frames,candidate_count,review,created,updated)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'','[]',NULL,'{}',?,?)
        """, (gid, campaign, index, sequence["ra"], sequence["dec"], _radius(size), size, sequence["skycell"],
              sequence["night"], role, _json(sequence), status, now, now))
        self.conn.executemany("INSERT OR IGNORE INTO exposures VALUES(?,?,?,?)",
                              [(gid, *entry) for entry in _exposures(sequence["frames"])])

    def claim(self, campaign, index, sequence, size):
        """Atomically reserve a new group. An existing live/reviewed footprint wins."""
        if not campaign or campaign == LEGACY or type(index) is not int or index < 0:
            raise ValueError("Invalid campaign or tile index")
        gid = store.group_id(sequence, size)
        with self._write():
            if self.occupied(sequence["ra"], sequence["dec"], size) or self.seen_sequence(sequence, size):
                return None
            if self.conn.execute("SELECT 1 FROM searches WHERE gid=? OR (campaign=? AND tile_index=? AND status<>'unusable')",
                                 (gid, campaign, index)).fetchone():
                return None
            self._insert(gid, campaign, index, sequence, size, "search", "reserved")
        return gid

    def update(self, gid, status, detail=""):
        """Record download state; a review can only be completed with finish()."""
        if status not in ("reserved", "ready", "unusable"):
            raise ValueError("Use finish() to record a completed visual review")
        with self._write():
            old = self.conn.execute("SELECT status FROM searches WHERE gid=?", (gid,)).fetchone()
            if old is None:
                raise KeyError(gid)
            if old["status"] != status and (old["status"] not in ("reserved", "ready") or status == "reserved"):
                raise ValueError("Illegal search state transition")
            self.conn.execute("UPDATE searches SET status=?,detail=?,updated=? WHERE gid=?",
                              (status, str(detail), store.now(), gid))

    def _snapshot(self, gid, group):
        self.conn.execute("UPDATE searches SET status=?,actual_frames=?,candidate_count=?,review=?,updated=? WHERE gid=?",
                          ("reviewed" if group.get("reviewed") else "ready", _json(_actual(group)),
                           len(group.get("candidates", [])) if group.get("reviewed") else None,
                           _json(group.get("review", {})), store.now(), gid))

    def enqueue_screen(self, group):
        screen = group["screening"]
        tracks = screen["tracks"]
        if not screen["id"] or not tracks or group.get("released") or group.get("reviewed"):
            raise ValueError("A queued group needs retained pixels and a positive FITS screen")
        gid = group["id"]
        with self._write():
            row = self.conn.execute("SELECT status FROM searches WHERE gid=?", (gid,)).fetchone()
            if not row or row[0] == "unusable":
                raise ValueError("Screened group has no usable search reservation")
            if row[0] == "reviewed":
                return
            self._snapshot(gid, group)
            self.conn.execute("INSERT OR IGNORE INTO review_queue(gid,screen_id,tracks,queued_at) VALUES(?,?,?,?)",
                              (gid, screen["id"], len(tracks), store.now()))
            saved = self.conn.execute("SELECT screen_id,tracks FROM review_queue WHERE gid=?", (gid,)).fetchone()
            if tuple(saved) != (screen["id"], len(tracks)):
                raise ValueError("Queued measurements differ from the saved FITS screen")

    def pending_reviews(self, limit=None):
        rows = self.conn.execute("""SELECT q.gid,q.screen_id,q.tracks,s.campaign
            FROM review_queue q JOIN searches s USING(gid) WHERE q.finished_at IS NULL
            ORDER BY q.queued_at,q.gid LIMIT ?""", (-1 if limit is None else limit,))
        return [dict(row) for row in rows]

    def restore_pending_screens(self, campaign=None):
        query = """SELECT s.gid FROM searches s WHERE s.status='ready' AND s.role='search'
            AND NOT EXISTS (SELECT 1 FROM review_queue q WHERE q.gid=s.gid)"""
        args = ()
        if campaign is not None:
            query += " AND s.campaign=?"
            args = (campaign,)
        for (gid,) in self.conn.execute(query, args).fetchall():
            try:
                group = store.group(gid)
            except FileNotFoundError:
                continue
            if not group["reviewed"] and not group["released"] and (group.get("screening") or {}).get("tracks"):
                self.enqueue_screen(group)

    def finish_queued_review(self, gid, screen_id):
        group = store.group(gid)
        if not group["reviewed"] or any(c["status"] in {"pending", "query_error"} for c in group["candidates"]):
            return False
        with self._write():
            self.conn.execute("UPDATE review_queue SET finished_at=COALESCE(finished_at,?) WHERE gid=? AND screen_id=?",
                              (store.now(), gid, screen_id))
        return True

    def finish(self, gid, group):
        """Atomically record original UTC measurements and durable review provenance."""
        if (group.get("id") != gid or not group.get("reviewed") or not group.get("review", {}).get("id")
                or len(group.get("frames", [])) < 3):
            raise ValueError("A completed screening or visual review of at least three frames is required")
        if not all(f.get("utc") and math.isfinite(f.get("jd_utc", float("nan"))) for f in group["frames"]):
            raise ValueError("Actual UTC midpoints required")
        with self._write():
            old = self.conn.execute("SELECT status FROM searches WHERE gid=?", (gid,)).fetchone()
            if not old:
                raise KeyError(gid)
            if old["status"] == "unusable":
                raise ValueError("Rejected group cannot be counted as a completed review")
            self._snapshot(gid, group)

    def import_groups(self, groups):
        """Idempotently include past groups, even when their images have been released."""
        imported = 0
        with self._write():
            for g in groups:
                gid = g["id"]
                old = self.conn.execute("SELECT campaign,review,status FROM searches WHERE gid=?", (gid,)).fetchone()
                status = "reviewed" if g.get("reviewed") else "ready"
                if old:
                    if old["campaign"] != LEGACY or (old["status"] == status and json.loads(old["review"]) == g.get("review", {})):
                        continue
                    if old["status"] == "reviewed" and not g.get("reviewed"):
                        continue
                else:
                    sequence = {k: g[k] for k in ("ra", "dec", "skycell", "night")}
                    sequence["frames"] = _actual(g)
                    self._insert(gid, LEGACY, None, sequence, g["size"], g.get("field_role", "search"), status)
                    imported += 1
                self._snapshot(gid, g)
        return imported

    def rows(self, campaign, status=None, *, include_queued=False):
        where = ["campaign=?"] if campaign is not None else []
        args = [campaign] if campaign is not None else []
        if status is not None:
            if status not in STATUSES:
                raise ValueError("Unknown search status")
            where.append("(status=? OR gid IN (SELECT gid FROM review_queue))" if include_queued else "status=?")
            args.append(status)
        query = "SELECT * FROM searches" + (" WHERE " + " AND ".join(where) if where else "")
        records = [dict(r) for r in self.conn.execute(query + " ORDER BY tile_index,created,gid", args)]
        for r in records:
            for k in ("sequence", "actual_frames", "review"):
                r[k] = json.loads(r[k])
        return records

    def counts(self, campaign):
        result = dict.fromkeys(STATUSES, 0)
        result.update(self.conn.execute("SELECT status,count(*) FROM searches WHERE campaign=? GROUP BY status", (campaign,)))
        return result
