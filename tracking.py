"""Persistent footprint reservations for individual downloads and named strip plans."""

from contextlib import closing

import ledger
import store


class AlreadySearched(ValueError):
    pass


def initialize():
    with closing(ledger.Ledger()) as db:
        if not db.conn.execute("SELECT 1 FROM searches LIMIT 1").fetchone():
            db.import_groups(store.groups(True))


def acquire(sequence, size, owner, label=None, role="search", restore=False):
    from archive import EmptyFrameError

    gid = store.group_id(sequence, size)
    with closing(ledger.Ledger()) as db:
        row = db.conn.execute("SELECT campaign,status FROM searches WHERE gid=?", (gid,)).fetchone()
        if row and row["status"] == "reviewed":
            if restore:
                existing = store.group(gid)
                if existing.get("retention"):
                    return existing
                return store.acquire(sequence, size, label, role)
            raise AlreadySearched(f"Previously reviewed {gid}")
        if row and (row["campaign"] != owner or row["status"] == "unusable"):
            raise AlreadySearched(f"Previously recorded or reserved {gid}")
        if not row:
            if not db.claim(owner, int(gid[4:16], 16), sequence, size):
                raise AlreadySearched("This footprint intersects a previously recorded or reserved group")
        try:
            g = store.acquire(sequence, size, label, role)
        except EmptyFrameError as error:
            db.update(gid, "unusable", str(error))
            raise
        db.update(gid, "ready")
        if role == "control":
            db.conn.execute("UPDATE searches SET role='control' WHERE gid=?", (gid,))
        return g


def sync(gid):
    g = store.group(gid)
    with closing(ledger.Ledger()) as db:
        row = db.conn.execute("SELECT campaign,status FROM searches WHERE gid=?", (gid,)).fetchone()
        if row and g["reviewed"] and (row["campaign"].startswith("manual-") or row["status"] in ("reserved", "ready")):
            db.finish(gid, g)
        else:
            db.import_groups([g])


def finish_review(gid):
    sync(gid)
    store.retain_candidates(gid)
