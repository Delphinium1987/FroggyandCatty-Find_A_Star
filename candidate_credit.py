"""Local, versioned attribution evidence. Scientific observations remain their original records."""

import hashlib
import json
from contextlib import closing, nullcontext

import credit
import store


class StaleCredit(ValueError):
    pass


def _assessment(item,records,group=None):
    import credit_mpc
    number = credit_mpc.number_for(item)
    receipt = credit_mpc.cached(number) if number else None
    combined = credit_mpc.merge(records or {},receipt) if receipt else records
    result = credit.assess(item,combined,group=group)
    result["mpc_number"] = number
    if receipt:
        source = receipt if receipt.get("status")=="found" else receipt.get("last_success") or receipt
        result["discovery_source"] = {k:source.get(k) for k in
            ("status","number","name","discovery_date","publication_date","location","obs_code","checked_at","source_url","error")}
        if receipt is not source:
            result["discovery_source"]["latest_lookup_status"] = receipt["status"]
            result["discovery_source"]["latest_lookup_error"] = receipt.get("error")
    return result


def legacy(group, candidate):
    return _assessment(candidate,candidate.get("credit_records"),group)


def _facts(db, gid):
    row = db.execute("SELECT records FROM linkage_credit_updates WHERE linkage_id=? ORDER BY seq DESC LIMIT 1",
                     (gid,)).fetchone()
    return json.loads(row[0]) if row else {}


def cross(db, item):
    return _assessment(item, _facts(db,item["linkage_id"]))


def _legacy_candidate(group, cid):
    candidates = [c for key in ("candidates","supplemental_candidates") for c in group.get(key,[])
                  if c.get("id") == cid]
    if len(candidates) != 1:
        raise ValueError("候选标识已变化，请重新选择")
    return candidates[0]


def _revision(item, records, group):
    # The same legacy candidate number can be reused after a new visual review.
    target = (group or {}).get("review"),item.get("linkage_id") or item.get("id"),item.get("status")
    measurements = item.get("epochs",item.get("observations",[]))
    content = json.dumps([target,measurements,records],sort_keys=True,separators=(",",":"),allow_nan=False)
    return hashlib.sha256(content.encode()).hexdigest()


def _response(item, records, group=None):
    return {"assessment":_assessment(item,records,group), "records":records,
            "revision":_revision(item,records,group),"readonly":item.get("linkage_id")=="control-shindo"}


def _target(gid, group, candidate):
    if gid and group is None and candidate is None:
        return "link",store.identifier(gid),None
    if gid is None and group and candidate:
        return "legacy",store.identifier(group),store.identifier(candidate)
    raise ValueError("请指定一条跨夜轨链，或一个图组及其候选号")


def read(gid=None, group=None, candidate=None):
    kind,target,cid = _target(gid,group,candidate)
    if kind=="legacy":
        g = store.group(target)
        c = _legacy_candidate(g,cid)
        return _response(c,c.get("credit_records",{}),g)
    if target=="control-shindo":
        return _response(store.read_json(store.DATA/"linkages/control-shindo/control.json"),{})
    import link_db
    with closing(link_db.connect()) as db:
        item = link_db.read_fit(db,target)
        return _response(item,_facts(db,target))


def lookup(gid,group,candidate):
    import credit_mpc
    current = read(gid,group,candidate)
    number = current["assessment"]["mpc_number"]
    if not number:
        raise ValueError("此候选尚无可核对的已编号身份")
    receipt = credit_mpc.lookup(number,refresh=True,renew_volume=True)
    import catalog_view
    catalog_view.invalidate()
    result = read(gid,group,candidate)
    result["lookup"] = receipt
    return result


def sync_known(limit=None):
    """Populate original discoverer records once per numbered identity, outside the viewer's read path."""
    import credit_mpc
    import link_db
    from collections import Counter
    if limit is not None and limit < 1:
        raise ValueError("核对上限必须为正整数")
    numbers = set()
    groups = set(store.observation_ids())
    groups.update(p.name for p in (store.DATA/"observation-index"/"dismissed").glob("ps1-*") if p.is_file())
    for gid in groups:
        try:
            group = store.group(gid)
        except FileNotFoundError:
            continue
        for candidate in (*group.get("candidates",[]),*group.get("supplemental_candidates",[])):
            if n := credit_mpc.number_for(candidate):
                numbers.add(n)
    with closing(link_db.connect()) as db:
        for row in db.execute("SELECT linkage_id FROM linkages WHERE status='known_match'"):
            if n := credit_mpc.number_for(link_db.read_fit(db,row[0])):
                numbers.add(n)
    tally=Counter()
    errors={}
    checked=0
    for n in sorted(numbers,key=int):
        cached=credit_mpc.cached(n)
        if cached and cached.get("status")=="found":
            tally["cached"]+=1
            continue
        if limit is not None and checked>=limit:
            tally["waiting"]+=1
            continue
        result=credit_mpc.lookup(n,refresh=True)
        checked+=1
        tally[result["status"]]+=1
        if result["status"]!="found":
            errors[str(n)]=result.get("error") or result["status"]
    import catalog_view
    catalog_view.invalidate()
    return {"numbered_objects":len(numbers),"outcomes":dict(tally),"unresolved":errors}


def _updated(item, previous, new, expected, group=None):
    if expected != _revision(item,previous,group):
        raise StaleCredit("候选或署名证据已更新，请重新读取后再保存")
    return credit.validate(new,item,group=group)


def save(gid, group, candidate, revision, records):
    kind,target,cid = _target(gid,group,candidate)
    if not isinstance(records,dict):
        raise ValueError("证据记录须为 JSON 对象")
    if kind=="legacy":
        with store.lock():
            g = store.group(target)
            c = _legacy_candidate(g,cid)
            old = c.get("credit_records",{})
            new = _updated(c,old,records,revision,g)
            if new != old:
                c.setdefault("credit_history",[]).append({"at":store.now(),"previous":old})
                c["credit_records"] = new
                store.save_group(g)
        import catalog_view
        catalog_view.invalidate()
        return _response(c,new,g)
    if target == "control-shindo":
        raise ValueError("已知天体演练对照为只读")
    import link_db
    with closing(link_db.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        item = link_db.read_fit(db,target)
        old = _facts(db,target)
        new = _updated(item,old,records,revision)
        if new!=old:
            db.execute("INSERT INTO linkage_credit_updates(linkage_id,at,records) VALUES(?,?,?)",
                       (target,store.now(),link_db.encode(new)))
            db.execute("DELETE FROM linkage_credit_index WHERE linkage_id=?", (target,))
        return _response(item,new)


def refresh_index(db):
    import link_db
    marker = store.DATA/"credit-sources"/".revision"
    try:
        stamp = marker.read_text(encoding="utf-8")
    except FileNotFoundError:
        stamp = ""
    old = db.execute("SELECT stamp FROM credit_cache_state WHERE id=1").fetchone()
    missing = """SELECT l.linkage_id FROM linkages l LEFT JOIN linkage_credit_index c USING(linkage_id)
        WHERE c.linkage_id IS NULL"""
    if old and old[0]==stamp and not db.execute(missing+" LIMIT 1").fetchone():
        return
    with nullcontext() if db.in_transaction else db:
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        if not old or old[0]!=stamp:
            db.execute("""DELETE FROM linkage_credit_index WHERE linkage_id IN
                (SELECT linkage_id FROM linkages WHERE status='known_match')""")
            db.execute("INSERT OR REPLACE INTO credit_cache_state VALUES(1,?)",(stamp,))
        for row in db.execute(missing).fetchall():
            gid = row[0]
            assessment = cross(db,link_db.read_fit(db,gid))
            roles = assessment["roles"]
            events = assessment["events"]
            outcomes = {"new_designation":int(any(e["kind"]=="new_designation" for e in events))}
            for role in roles:
                outcomes[role+"_credit"] = int(roles[role]["status"]=="confirmed" and roles[role]["attribution"]=="team")
            db.execute("INSERT INTO linkage_credit_index VALUES(?,?,?,?,?)",
                       (gid,*(roles[r]["status"] for r in ("discovery","linkage","measurement")),
                        link_db.encode({"roles":roles,"outcomes":outcomes})))
