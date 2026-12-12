"""Cross-night catalog and run ledger. The legacy survey can keep its own WAL writer."""

import hashlib
import json
import re
import sqlite3
from contextlib import nullcontext

import store

STATUS_GROUPS = {
    "hold": ("two_night_hold",),
    "manual": ("needs_images","verification_partial"),
    "confirmed_unmatched": ("confirmed_unmatched","confirmed_itf_unmatched"),
    "awaiting_sol": ("linked", "precovered", "awaiting_sol", "sol_reviewed", "inconclusive"),
    "known_match": ("known_match",),
    "rejected": ("pixel_vetoed", "rejected", "mixed_known"),
    "error": ("evidence_incomplete", "query_error", "review_error"),
}

# Only requeue an old image-limited record when its original members qualify for ITF review.
ITF_IMAGE_WAIT = """(status='needs_images' AND n_nights>=3 AND json_type(evidence,'$.verification.require_sb_ident') IS NULL AND NOT EXISTS (
    SELECT 1 FROM json_each(orbit_result,'$.epochs') e WHERE json_extract(e.value,'$.source') IS NOT 'itf'))"""

SORTS = {
    "priority": """CASE l.status WHEN 'confirmed_unmatched' THEN 0 WHEN 'confirmed_itf_unmatched' THEN 0 WHEN 'precovered' THEN 1
                   WHEN 'linked' THEN 2 WHEN 'awaiting_sol' THEN 2 ELSE 3 END,
                   l.n_nights DESC,l.arc_days DESC,l.rms""",
    "points": "l.n_obs DESC,l.n_nights DESC,l.rms",
    "rms": "l.rms ASC",
    "arc": "l.arc_days DESC",
    "updated": "l.updated DESC",
}

CREDIT_ROLES = ("discovery", "linkage", "measurement")
OUTCOME_FIELDS = ("new_designation", "discovery_credit", "linkage_credit", "measurement_credit")
OUTCOME_VALUES = tuple(f"json_extract(summary,'$.outcomes.{field}')" for field in OUTCOME_FIELDS)
HAS_OUTCOMES = "(" + " OR ".join(value + ">0" for value in OUTCOME_VALUES) + ")"
OVERVIEW_MMAP = "PRAGMA mmap_size=2147418112"

QUEUE_FIELDS = """l.linkage_id,l.status,l.n_nights,l.n_obs,l.arc_days,l.rms,l.updated"""
QUEUE_OBSERVATIONS = """
    coalesce(json_array_length(l.orbit_result,'$.precovered'),0) precovered,
    (SELECT json_group_array(DISTINCT json_extract(value,'$.source'))
     FROM json_each(l.orbit_result,'$.epochs')) sources,
    (SELECT json_group_array(DISTINCT json_extract(value,'$.night'))
     FROM json_each(l.orbit_result,'$.epochs')) nights,
    (SELECT json_group_array(DISTINCT json_extract(value,'$.night'))
     FROM json_each(l.evidence,'$.epochs') WHERE json_extract(value,'$.images.warp') IS NOT NULL) image_nights"""


SCHEMA = """
CREATE TABLE IF NOT EXISTS catalog_detections (
    det_id TEXT PRIMARY KEY, source TEXT NOT NULL, tracklet_id TEXT, obs_code TEXT NOT NULL,
    night TEXT NOT NULL, jd_utc REAL NOT NULL, ra_deg REAL NOT NULL, dec_deg REAL NOT NULL,
    mag REAL, band TEXT, snr REAL, flags_json TEXT NOT NULL DEFAULT '{}',
    known_status TEXT NOT NULL DEFAULT 'unchecked', known_object TEXT
);
CREATE INDEX IF NOT EXISTS catalog_night ON catalog_detections(night, obs_code, dec_deg);
CREATE INDEX IF NOT EXISTS catalog_time ON catalog_detections(jd_utc);
CREATE INDEX IF NOT EXISTS catalog_source ON catalog_detections(source);
CREATE TABLE IF NOT EXISTS link_runs (
    name TEXT PRIMARY KEY, config TEXT NOT NULL, status TEXT NOT NULL,
    pause INTEGER NOT NULL DEFAULT 0, error TEXT, updated TEXT NOT NULL, selection TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS run_inputs (
    run TEXT NOT NULL REFERENCES link_runs(name), night TEXT NOT NULL, det_id TEXT NOT NULL,
    initial_status TEXT NOT NULL DEFAULT 'unchecked',
    PRIMARY KEY(run,night,det_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS link_windows (
    run TEXT NOT NULL REFERENCES link_runs(name), first TEXT NOT NULL, last TEXT NOT NULL,
    done INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(run,first)
);
CREATE TABLE IF NOT EXISTS linkages (
    linkage_id TEXT PRIMARY KEY, status TEXT NOT NULL, n_nights INTEGER NOT NULL,
    n_obs INTEGER NOT NULL, arc_days REAL NOT NULL, rms REAL NOT NULL,
    orbit_result TEXT NOT NULL, evidence TEXT, updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS run_links (
    run TEXT NOT NULL REFERENCES link_runs(name), linkage_id TEXT NOT NULL REFERENCES linkages(linkage_id),
    PRIMARY KEY(run,linkage_id)
);
CREATE TABLE IF NOT EXISTS run_tracklets (
    run TEXT NOT NULL REFERENCES link_runs(name), members TEXT NOT NULL, PRIMARY KEY(run,members)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS run_tracklet_points (
    run TEXT NOT NULL REFERENCES link_runs(name), det_id TEXT NOT NULL, PRIMARY KEY(run,det_id)
) WITHOUT ROWID;
"""


def connect():
    store.DATA.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(store.DATA / "linkages.sqlite3", timeout=60)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    if db.execute("PRAGMA user_version").fetchone()[0] < 7:
        try:
            with store.lock("link-schema"):
                _upgrade(db)
        except BaseException:
            db.close()
            raise
    return db


def _credit_schema(db):
    db.executescript("""
        BEGIN IMMEDIATE;
        CREATE TABLE IF NOT EXISTS linkage_credit_updates(
            seq INTEGER PRIMARY KEY, linkage_id TEXT NOT NULL REFERENCES linkages(linkage_id),
            at TEXT NOT NULL, records TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS credit_history ON linkage_credit_updates(linkage_id,seq);
        CREATE TABLE IF NOT EXISTS linkage_credit_index(
            linkage_id TEXT PRIMARY KEY REFERENCES linkages(linkage_id),
            discovery TEXT NOT NULL, linkage TEXT NOT NULL, measurement TEXT NOT NULL, summary TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS credit_cache_state(id INTEGER PRIMARY KEY, stamp TEXT NOT NULL);
        CREATE TRIGGER IF NOT EXISTS invalidate_credit_on_review AFTER UPDATE OF status,orbit_result,evidence ON linkages
            BEGIN DELETE FROM linkage_credit_index WHERE linkage_id=NEW.linkage_id; END;
        COMMIT;""")


def _overview_schema(db):
    """Keep derived totals valid across the viewer, CLI and concurrent workers."""
    db.execute(OVERVIEW_MMAP)
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE INDEX IF NOT EXISTS linkage_queue_fields ON linkages
            (linkage_id,status,n_nights,arc_days,rms,updated)""")
        db.execute("""CREATE INDEX IF NOT EXISTS linkage_precoveries ON linkages
            (linkage_id,json_array_length(orbit_result,'$.precovered'))
            WHERE json_array_length(orbit_result,'$.precovered')>0""")
        db.execute("CREATE INDEX IF NOT EXISTS linkage_reported_outcomes ON linkage_credit_index(linkage_id) WHERE " + HAS_OUTCOMES)
        db.execute("CREATE INDEX IF NOT EXISTS linkage_runs ON run_links(linkage_id,run)")
        db.execute("""CREATE TABLE link_overview_cache(
            run TEXT PRIMARY KEY, metrics TEXT, verdicts TEXT) WITHOUT ROWID""")
        # The empty key holds catalog totals and the all-runs queue. Real run names
        # are non-empty. Updating one shared fit must invalidate every owning run.
        for table in ("run_tracklets", "run_tracklet_points", "run_links"):
            for event, keys in (("INSERT","NEW.run"), ("DELETE","OLD.run"), ("UPDATE","OLD.run,NEW.run")):
                if table == "run_links":
                    invalidate = f"DELETE FROM link_overview_cache WHERE run IN ({keys});"
                else:
                    invalidate = f"UPDATE link_overview_cache SET metrics=NULL WHERE run IN ({keys}) AND metrics IS NOT NULL;"
                db.execute(f"""CREATE TRIGGER invalidate_{table}_{event} AFTER {event} ON {table}
                    BEGIN {invalidate} END""")
        db.execute("""CREATE TRIGGER invalidate_run_config AFTER UPDATE OF config ON link_runs
            BEGIN DELETE FROM link_overview_cache WHERE run=OLD.name; END""")
        db.execute("""CREATE TRIGGER invalidate_run_delete AFTER DELETE ON link_runs
            BEGIN DELETE FROM link_overview_cache WHERE run=OLD.name; END""")
        # Catalog membership affects cross-source precovery counts, but flags
        # written during known-object filtering do not.
        for event in ("INSERT", "DELETE", "UPDATE OF det_id,source"):
            db.execute(f"""CREATE TRIGGER invalidate_catalog_{event.split()[0]} AFTER {event} ON catalog_detections
                WHEN EXISTS(SELECT 1 FROM link_overview_cache WHERE run='' AND metrics IS NOT NULL)
                BEGIN UPDATE link_overview_cache SET metrics=NULL; END""")
        for event in ("INSERT", "DELETE"):
            db.execute(f"""CREATE TRIGGER invalidate_verdicts_{event} AFTER {event} ON linkages
                BEGIN UPDATE link_overview_cache SET verdicts=NULL WHERE run='' AND verdicts IS NOT NULL; END""")
        db.execute("""CREATE TRIGGER invalidate_verdicts_update
            AFTER UPDATE OF status,n_nights,evidence,orbit_result ON linkages
            BEGIN UPDATE link_overview_cache SET verdicts=NULL WHERE run IN
                (SELECT run FROM run_links WHERE linkage_id=NEW.linkage_id UNION ALL SELECT ''); END""")
        db.execute("""CREATE TRIGGER invalidate_precoveries AFTER UPDATE OF orbit_result ON linkages
            BEGIN UPDATE link_overview_cache SET metrics=NULL
                WHERE run IN (SELECT run FROM run_links WHERE linkage_id=NEW.linkage_id); END""")
        db.execute("PRAGMA user_version=6")


def _upgrade(db):
    if db.execute("PRAGMA user_version").fetchone()[0] < 1:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)
        # Accept ledgers created by an early preview of the cross-night workbench.
        with db:
            for table, column, default in (("link_runs","selection","{}"),("run_inputs","initial_status","unchecked")):
                if column not in {r[1] for r in db.execute(f"PRAGMA table_info({table})")}:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT NOT NULL DEFAULT '{default}'")
            db.execute("PRAGMA user_version=1")
    # Some early window ledgers have a version number but no attribution tables.
    _credit_schema(db)
    if db.execute("PRAGMA user_version").fetchone()[0] < 2:
        db.execute("PRAGMA user_version=2")
    if db.execute("PRAGMA user_version").fetchone()[0] < 3:
        with db:
            db.execute("BEGIN IMMEDIATE")
            if "elapsed_s" not in {r[1] for r in db.execute("PRAGMA table_info(link_windows)")}:
                db.execute("ALTER TABLE link_windows ADD COLUMN elapsed_s REAL")
            db.execute("DELETE FROM linkage_credit_index")
            db.execute("PRAGMA user_version=3")
    if db.execute("PRAGMA user_version").fetchone()[0] < 4:
        db.executescript("""
        BEGIN IMMEDIATE;
        ALTER TABLE link_windows ADD COLUMN state TEXT NOT NULL DEFAULT 'pending';
        ALTER TABLE link_windows ADD COLUMN started_at TEXT;
        UPDATE link_windows SET state='done' WHERE done=1;
        ALTER TABLE link_runs ADD COLUMN session_start TEXT;
        ALTER TABLE link_runs ADD COLUMN session_baseline INTEGER NOT NULL DEFAULT 0;
        CREATE TABLE link_reviews(
            id TEXT PRIMARY KEY, run TEXT NOT NULL REFERENCES link_runs(name),
            settings TEXT NOT NULL, status TEXT NOT NULL, started_at TEXT NOT NULL);
        CREATE TABLE link_review_items(
            review TEXT NOT NULL REFERENCES link_reviews(id), seq INTEGER NOT NULL,
            linkage_id TEXT NOT NULL REFERENCES linkages(linkage_id), outcome TEXT,
            PRIMARY KEY(review, linkage_id), UNIQUE(review,seq));
        PRAGMA user_version=4;
        COMMIT;""")
    if db.execute("PRAGMA user_version").fetchone()[0] < 5:
        db.executescript("""
        BEGIN IMMEDIATE;
        ALTER TABLE link_windows ADD COLUMN ps1_pair_fits INTEGER;
        ALTER TABLE link_windows ADD COLUMN ps1_pairs_skipped INTEGER;
        PRAGMA user_version=5;
        COMMIT;""")
    if db.execute("PRAGMA user_version").fetchone()[0] < 6:
        _overview_schema(db)
    if db.execute("PRAGMA user_version").fetchone()[0] < 7:
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DROP INDEX linkage_queue_fields")
            db.execute("""CREATE INDEX linkage_queue_fields ON linkages
                (linkage_id,status,n_nights,n_obs,arc_days,rms,updated)""")
            # One change per ID, including deletions. A timestamp alone would
            # miss reviews committed in the same second by another process.
            db.execute("""CREATE TABLE linkage_changes(
                revision INTEGER PRIMARY KEY AUTOINCREMENT, linkage_id TEXT NOT NULL UNIQUE)""")
            for table in ("linkages", "run_links"):
                for action, row in (("INSERT","NEW"), ("UPDATE","NEW"), ("DELETE","OLD")):
                    db.execute(f"""CREATE TRIGGER track_{table}_{action} AFTER {action} ON {table}
                        BEGIN
                            DELETE FROM linkage_changes WHERE linkage_id={row}.linkage_id;
                            INSERT INTO linkage_changes(linkage_id) VALUES({row}.linkage_id);
                        END""")
                db.execute(f"""CREATE TRIGGER track_{table}_old_id AFTER UPDATE OF linkage_id ON {table}
                    WHEN OLD.linkage_id<>NEW.linkage_id BEGIN
                        DELETE FROM linkage_changes WHERE linkage_id=OLD.linkage_id;
                        INSERT INTO linkage_changes(linkage_id) VALUES(OLD.linkage_id);
                    END""")
            db.execute("PRAGMA user_version=7")


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def save_fit(db, name, fit, *, min_nights=2):
    epochs = fit["epochs"]
    ids = sorted({p["det_id"] for p in epochs})
    nights = {p["night"] for p in epochs}
    if len(ids) != len(epochs) or len(nights) < 2:
        raise ValueError("跨夜轨链成员重复或只覆盖一晚")
    gid = "lnk-" + hashlib.sha256(encode(ids).encode()).hexdigest()[:20]
    times = [p["jd_utc"] for p in epochs]
    status = "precovered" if fit.get("precovered") else "linked"
    if len(nights)<min_nights:
        status = "two_night_hold"
    db.execute("""INSERT OR IGNORE INTO linkages VALUES(?,?,?,?,?,?,?,NULL,?)""",
               (gid, status, len(nights), len(ids), max(times)-min(times), fit["rms"], encode(fit), store.now()))
    db.execute("INSERT OR IGNORE INTO run_links VALUES(?,?)", (name, gid))
    if status!="two_night_hold":
        db.execute("UPDATE linkages SET status=?,updated=? WHERE linkage_id=? AND status='two_night_hold'",
                   (status,store.now(),gid))
    return gid


def read_fit(db, gid, *, preload=None):
    gid = store.identifier(gid)
    row = preload.record(db,gid) if preload is not None else None
    if row is None:
        row = db.execute("SELECT * FROM linkages WHERE linkage_id=?", (gid,)).fetchone()
    if row is None:
        raise FileNotFoundError(gid)
    data = dict(row)
    data.update(json.loads(data.pop("orbit_result")))
    data["evidence"] = json.loads(data["evidence"]) if data["evidence"] else None
    return data


def linkage(db, gid, *, preload=None):
    import candidate_credit
    data = read_fit(db,gid,preload=preload)
    data["credit"] = candidate_credit.cross(db,data)
    return data


def _queue_stage(threshold):
    # A shared fit can be admitted in one run and retained as a short seed in another.
    return ("CASE WHEN l.status IN ('linked','precovered') AND l.n_nights<"+threshold+
            " THEN 'two_night_hold' ELSE l.status END")


def _run_metrics(db, name):
    return dict(db.execute("""
        SELECT (SELECT count(*) FROM run_tracklets WHERE run=:run) tracklets,
               (SELECT count(*) FROM run_tracklet_points WHERE run=:run) paired_points,
               (SELECT coalesce(sum(json_array_length(l.orbit_result,'$.precovered')),0)
                FROM run_links m JOIN linkages l INDEXED BY linkage_precoveries USING(linkage_id)
                WHERE m.run=:run AND json_array_length(l.orbit_result,'$.precovered')>0) precovered,
               (SELECT count(DISTINCT a.value) FROM run_links m JOIN linkages l INDEXED BY linkage_precoveries USING(linkage_id)
                JOIN json_each(l.orbit_result,'$.precovered') a JOIN catalog_detections d ON d.det_id=a.value
                WHERE m.run=:run AND json_array_length(l.orbit_result,'$.precovered')>0
                AND EXISTS (SELECT 1 FROM json_each(l.orbit_result,'$.epochs') seed
                    WHERE json_extract(seed.value,'$.source') != d.source AND json_extract(seed.value,'$.det_id')
                    NOT IN (SELECT value FROM json_each(l.orbit_result,'$.precovered')))) cross_source_precovered
        """, {"run": name}).fetchone())


def _run_verdicts(db, name, threshold):
    rows = db.execute("SELECT "+_queue_stage("?")+
        ",count(*),sum(l.n_nights>=?) FROM run_links m JOIN linkages l INDEXED BY linkage_queue_fields"
        " USING(linkage_id) WHERE m.run=? GROUP BY 1", (threshold,threshold,name)).fetchall()
    statuses = {stage:total for stage,total,_ in rows}
    candidates = sum(admitted for _,_,admitted in rows)
    retryable = sum(statuses.get(s,0) for s in (*STATUS_GROUPS["error"], "verification_partial"))
    if statuses.get("needs_images"):
        retryable += db.execute("SELECT count(*) FROM run_links JOIN linkages INDEXED BY linkage_queue_fields"
            " USING(linkage_id) WHERE run=? AND "+ITF_IMAGE_WAIT, (name,)).fetchone()[0]
    return dict(statuses=statuses, candidates=candidates, held=sum(statuses.values())-candidates, retryable=retryable)


def _groups(statuses):
    return {key: sum(statuses.get(s, 0) for s in values) for key, values in STATUS_GROUPS.items()}


def _summaries(db):
    cache = {row["run"]:dict(row) for row in db.execute("SELECT * FROM link_overview_cache")}
    updates = []
    catalog = cache.get("", {})
    if catalog.get("metrics"):
        counts = json.loads(catalog["metrics"])
    else:
        counts = dict(db.execute("SELECT source,count(*) FROM catalog_detections GROUP BY source"))
    if catalog.get("verdicts"):
        statuses = json.loads(catalog["verdicts"])
    else:
        statuses = dict(db.execute("SELECT status,count(*) FROM linkages INDEXED BY linkage_queue_fields GROUP BY status"))
    if not catalog.get("metrics") or not catalog.get("verdicts"):
        updates.append(("", encode(counts), encode(statuses)))
    queue_statuses = {"":statuses}
    runs = [dict(r) for r in db.execute("""
        SELECT r.name,r.status,r.pause,r.config,r.error,r.updated,r.selection,r.session_start,r.session_baseline,
               (SELECT count(*) FROM link_windows WHERE run=r.name AND done=1) completed,
               (SELECT count(*) FROM link_windows WHERE run=r.name) total,
               (SELECT round(sum(elapsed_s),3) FROM link_windows WHERE run=r.name) window_seconds
        FROM link_runs r ORDER BY updated DESC,r.name""")]
    for r in runs:
        r["config"] = json.loads(r["config"])
        r["selection"] = json.loads(r["selection"])
        r["review_min_nights"] = r["config"].get("min_nights", 3)
        r["config"].setdefault("min_nights", 2)
        r["config"].setdefault("wide_pairs", True)
        r["config"].setdefault("ps1_pair_budget", 0)
        r["window_states"] = [dict(w) for w in db.execute("""
            SELECT first,last,CASE WHEN done THEN 'done' ELSE state END state,started_at,elapsed_s,ps1_pair_fits,ps1_pairs_skipped
            FROM link_windows WHERE run=? ORDER BY first""", (r["name"],))]
        r["active_windows"] = [w for w in r["window_states"] if w["state"] == "running"]
        name = r["name"]
        saved = cache.get(name, {})
        metrics = json.loads(saved["metrics"]) if saved.get("metrics") else _run_metrics(db, name)
        if saved.get("verdicts"):
            verdicts = json.loads(saved["verdicts"])
        else:
            verdicts = _run_verdicts(db, name, r["config"]["min_nights"])
        if not saved.get("metrics") or not saved.get("verdicts"):
            updates.append((name, encode(metrics), encode(verdicts)))
        queue_statuses[name] = verdicts.pop("statuses")
        r.update(metrics, **verdicts, status_counts=_groups(queue_statuses[name]))
        last = db.execute("""SELECT id,status,started_at FROM link_reviews WHERE run=?
            AND status IN ('running','pausing','paused','interrupted','complete')
            ORDER BY status='complete',rowid DESC LIMIT 1""",
            (r["name"],)).fetchone()
        if last:
            completed, total = db.execute("SELECT count(outcome),count(*) FROM link_review_items WHERE review=?",
                                          (last["id"],)).fetchone()
            key = "completed_review" if last["status"] == "complete" else "resumable_review"
            r[key] = dict(last, completed=completed, total=total)
        if r["status"]=="complete" and "seed_points" in r["selection"]:
            r["singletons"] = r["selection"]["seed_points"]-r["paired_points"]
    return counts, runs, queue_statuses, updates


def _queue(db, run, offset, limit, credit_role, credit_status, status, sort, queue_statuses, search, preload):
    scope = " FROM linkages l INDEXED BY linkage_queue_fields"
    outcome_scope = " FROM linkage_credit_index c INDEXED BY linkage_reported_outcomes"
    queue_stage = "l.status"
    params = []
    predicates = []
    if run:
        scope += " JOIN run_links m USING(linkage_id) JOIN link_runs policy ON policy.name=m.run"
        outcome_scope += " JOIN run_links m USING(linkage_id)"
        queue_stage = _queue_stage("coalesce(json_extract(policy.config,'$.min_nights'),2)")
        predicates.append("m.run=?")
        params.append(run)
    if credit_status!="all":
        scope += " JOIN linkage_credit_index c USING(linkage_id)"
        fields = CREDIT_ROLES if credit_role=="all" else (credit_role,)
        predicates.append("("+ " OR ".join("c."+field+"=?" for field in fields)+")")
        params.extend([credit_status]*len(fields))
    if search:
        # Both scopes share linkage_id via USING. Only hexadecimal prefixes
        # receive a wildcard, so pasted punctuation is always literal.
        digits = search.removeprefix("lnk-")
        if re.fullmatch(r"[0-9a-f]{1,19}", digits):
            predicates.append("linkage_id GLOB ?")
            params.append("lnk-" + digits + "*")
        else:
            predicates.append("linkage_id=?")
            params.append("lnk-" + digits)
    if predicates:
        scope += " WHERE "+" AND ".join(predicates)
    statuses = queue_statuses.get(run or "", {})
    if credit_status != "all" or search:
        statuses = dict(db.execute("SELECT "+queue_stage+",count(*)" + scope + " GROUP BY 1", params))
    sums = ",".join("coalesce(sum("+value+"),0)" for value in OUTCOME_VALUES)
    totals = db.execute("SELECT "+sums+outcome_scope+" WHERE "+" AND ".join([HAS_OUTCOMES,*predicates]), params).fetchone()
    outcomes = dict(zip(OUTCOME_FIELDS, totals))
    groups = _groups(statuses)
    groups["all"] = sum(statuses.values())
    if status != "all":
        values = STATUS_GROUPS[status]
        scope += (" AND " if predicates else " WHERE ") + queue_stage+" IN (" + ",".join("?" for _ in values) + ")"
        params.extend(values)
    page_offset = offset
    if preload is not None and not search and credit_status == "all" and offset < groups[status]:
        # The reader maintains a sorted index for each batch. Recheck the short
        # list against the live snapshot to retain current policy and credit.
        page_ids = preload.ordered_ids(db, run, sort, status, limit, offset)
        if page_ids is not None and len(page_ids) == min(limit,groups[status]-offset):
            scope += (" WHERE " if not params else " AND ") + "linkage_id IN (" + ",".join("?" for _ in page_ids) + ")"
            params.extend(page_ids)
            page_offset = 0
    order = " ORDER BY " + SORTS[sort] + ",l.linkage_id"
    page = "SELECT "+QUEUE_FIELDS+","+queue_stage+" AS queue_stage"+scope+order+" LIMIT ? OFFSET ?"
    links = db.execute("WITH page AS MATERIALIZED ("+page+""")
                       SELECT l.*,c.summary FROM page l JOIN linkage_credit_index c USING(linkage_id)""" + order,
                       [*params, limit, page_offset])
    items = [dict(r) for r in links]
    ids = [item["linkage_id"] for item in items]
    observations = preload.summaries(db,ids) if preload is not None and ids else None
    if observations is None and ids:
        slots = ",".join("?" for _ in ids)
        observations = db.execute(f"""SELECT l.linkage_id,{QUEUE_OBSERVATIONS}
            FROM linkages l WHERE l.linkage_id IN ({slots})""", ids)
    by_id = {row["linkage_id"]:row for row in observations or ()}
    for item in items:
        item.update(by_id[item["linkage_id"]])
        item["credit"] = json.loads(item.pop("summary"))
        for field in ("sources", "nights", "image_nights"):
            item[field] = json.loads(item[field])
    return {"statuses": statuses, "reported_outcomes": outcomes,
            "total": groups[status], "status_counts": groups,
            "offset": offset, "linkages": items}


def overview(db, *, offset=0, limit=50, run=None, credit_role="all", credit_status="all",
             status="all", sort="priority", search="", preload=None):
    import candidate_credit
    if offset < 0 or not 1 <= limit <= 100:
        raise ValueError("轨链分页范围无效")
    if status not in ("all", *STATUS_GROUPS) or sort not in SORTS:
        raise ValueError("未知队列状态或排序方式")
    if credit_role not in ("all",*CREDIT_ROLES) or credit_status not in ("all","supported","pending","not_applicable","confirmed"):
        raise ValueError("未知署名类别或状态")
    if run:
        store.identifier(run)
    search = search.strip().lower()
    db.execute(OVERVIEW_MMAP)
    # Read counts and rows in the same WAL snapshot. Only publish cached totals
    # if no other process has committed since that snapshot was taken.
    own_transaction = not db.in_transaction
    with db if own_transaction else nullcontext():
        if own_transaction:
            db.execute("BEGIN")
        try:
            candidate_credit.refresh_index(db)
        except sqlite3.OperationalError as exc:
            # A worker may have committed between checking and filling the credit
            # index. Restart from a fresh snapshot before acquiring the write lock.
            if not own_transaction or exc.sqlite_errorcode & 255 != sqlite3.SQLITE_BUSY:
                raise
            db.rollback()
            db.execute("BEGIN IMMEDIATE")
            candidate_credit.refresh_index(db)
        counts, runs, statuses, updates = _summaries(db)
        data = _queue(db,run,offset,limit,credit_role,credit_status,status,sort,statuses,search,preload)
        if preload is not None:
            data["preload"] = preload.request(db, sum(statuses[""].values()))
        if updates:
            try:
                db.executemany("INSERT OR REPLACE INTO link_overview_cache VALUES(?,?,?)",updates)
            except sqlite3.OperationalError as exc:
                if exc.sqlite_errorcode & 255 != sqlite3.SQLITE_BUSY:
                    raise
        return dict(data, sources=counts, runs=runs, search=search)
