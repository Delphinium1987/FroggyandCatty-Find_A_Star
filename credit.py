"""Evidence-based local eligibility, with independently registered MPC attributions."""

from datetime import date, datetime, timezone
import json
import math
import re
from functools import lru_cache
from urllib.parse import parse_qs, urlsplit


ROLES = ("discovery", "linkage", "measurement")
STATUSES = ("supported", "pending", "not_applicable", "confirmed")
EVENTS = ("archived", "published", "submitted", "received", "accepted", "designation", "new_designation", "discovery_credit",
          "linkage_credit", "measurement_credit", "correction_credit")
LABELS = {"discovery": "发现", "linkage": "跨夜链接", "measurement": "天测"}
_MANUAL = {"name", "image", "method", "astCat", "ra", "dec", "jd_utc", "itf", "published","measured_at"}
_MEASURED = ("name","image","method","astCat","ra","dec","jd_utc")


@lru_cache(maxsize=4096)
def _utc_string(jd):
    from archive import Time
    return Time(jd,format="jd",scale="utc",precision=3).isot+"Z"


def _epochs(item, group):
    frames = {f.get("id"): f for f in (group or {}).get("frames", [])}
    cross = "epochs" in item or "linkage_id" in item
    rows = item.get("epochs", []) if cross else item.get("observations", [])
    provenance = item.get("control_provenance") or {}
    originals = {raw[12:]:raw for raw in provenance.get("original_obs80",[]) if isinstance(raw,str) and len(raw)==80}
    evidence = item.get("evidence")
    pixels = {e.get("det_id"):e for e in evidence.get("epochs",[]) if e.get("det_id")} if isinstance(evidence,dict) else {}
    result = []
    for row in rows:
        key = row.get("det_id") if cross else row.get("frame_id")
        if not key or row.get("is_missing_pred") or row.get("predicted_only"):
            continue
        frame = frames.get(key, {})
        pixel = pixels.get(key,{})
        utc = str(row.get("utc") or frame.get("utc") or "")
        flags = row.get("flags_json") or {}
        if isinstance(flags,str):
            try:
                flags = json.loads(flags)
            except ValueError:
                flags = {}
        if not isinstance(flags,dict):
            flags = {}
        original = flags.get("mpc80") or ""
        source = str(row.get("source") or "unknown").lower() if cross else "legacy_pixel"
        source = {"mpc_itf":"itf","ps1_dr2":"ps1","ps1_orphan":"ps1"}.get(source,source)
        restored = originals.get(original[12:]) if item.get("is_control") and original else None
        source_url = row.get("source_url") or frame.get("source_url") or ""
        if restored:
            source, original, source_url = "mpc_published",restored,provenance.get("source","")
        elif source=="itf":
            source_url = "https://minorplanetcenter.net/iau/ITF/itf.txt.gz"
        elif source=="mpc_published" and not source_url:
            source_url = "https://data.minorplanetcenter.net/api/get-obs"
        elif source=="ps1" and str(key).startswith("ps1-"):
            source_url = "https://catalogs.mast.stsci.edu/api/v0.1/panstarrs/dr2/detection.csv?detectID="+key[4:]
        jd = row.get("jd_utc") or frame.get("jd_utc")
        result.append({"id": key, "source": source, "source_url":source_url, "original_mpc80":original,
                       "exposure_id":pixel.get("archive_warp") or flags.get("imageid") or frame.get("filename") or "",
                       "catalog_object_id":flags.get("objid",""),"band":row.get("band") or frame.get("filter",""),
                       "astCat":flags.get("astCat"),"mode":flags.get("mode"),
                       "original_designation":original[:12].strip() if restored else "",
                       "tracklet_id":("" if restored else row.get("tracklet_id")) or "",
                       "local_tracklet_id":row.get("tracklet_id","") if restored else "",
                       "obs_code": row.get("obs_code") or frame.get("obs_code") or
                                   ("F51" if not cross else ""),
                       "night": row.get("night") or utc[:10] or (group or {}).get("night") or "",
                       "utc":utc or (_utc_string(jd) if jd else ""),
                       "exposure_utc":pixel.get("utc") or frame.get("utc") or "",
                       "exposure_jd_utc":pixel.get("exposure_jd_utc") or frame.get("jd_utc") or jd,
                       "exptime":(pixel.get("diagnostics") or {}).get("exptime") or frame.get("exptime"),
                       "jd_utc": jd,
                       "ra": row.get("ra_deg", row.get("ra")), "dec": row.get("dec_deg", row.get("dec"))})
    return result


def _fields(obj, allowed, where):
    if not isinstance(obj, dict) or not set(obj) <= allowed:
        raise ValueError(f"{where} 字段无效，请核对字段名")
    return dict(obj)


def _string(value, label):
    if not isinstance(value, str) or not value.strip() or len(value) > 4000 or "\0" in value:
        raise ValueError(f"{label} 须填写可读文本")
    return value.strip()


def _date(value):
    stamp = _string(value,"日期或时刻")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}",stamp):
        date.fromisoformat(stamp)
    else:
        dt = datetime.fromisoformat(stamp.replace("Z","+00:00"))
        if dt.tzinfo is None or "T" not in stamp:
            raise ValueError("具体时刻须使用带时区的 ISO 格式")
    return stamp


def _time_key(stamp):
    normalized = stamp+"T00:00:00Z" if len(stamp)==10 else stamp
    return datetime.fromisoformat(normalized.replace("Z","+00:00")).astimezone(timezone.utc)


def _mpc_credit_ref(reference, designation, *, assigning=False):
    # Validate that the reviewer supplied a locatable record, not that MPC endorsed it.
    # A receipt and a designation are never parsed as attributions.
    if re.search(r"收件|收据|received|receipt|acknowledg",reference,re.I):
        return False
    if not assigning and "临时编号" in reference:
        return False
    if re.search(r"\bMPEC\s+\d{4}[- ][A-Z][0-9A-Z]*\d\b",reference,re.I):
        return True
    if re.search(r"\bMPC\s+(?:(?:No\.?|#|编号|页码|通告|回函|记录|ID|公报)\s*[:：#-]?\s*)?"
                 r"(?:\d{5,}|[A-Z]{2,}[ /-]\d{2,})\b",reference,re.I):
        return True
    for url in re.findall(r"https?://[^\s<>]+",reference):
        p = urlsplit(url.rstrip(".,;，。；)"))
        hostname = (p.hostname or "").lower()
        if not (hostname=="minorplanetcenter.net" or hostname.endswith(".minorplanetcenter.net")):
            continue
        if re.fullmatch(r"/db_search/show_object/?",p.path,re.I):
            object_id = (parse_qs(p.query).get("object_id") or [""])[0]
            if object_id and (not object_id.isdecimal() or re.search(r"(?<!\d)"+re.escape(object_id)+r"(?!\d)",designation)):
                return True
        if (re.fullmatch(r"/mpec/[A-Za-z0-9]+/[A-Za-z0-9]+\.html?",p.path,re.I)
                or re.fullmatch(r"/iau/lists/NumberedMPs\d+\.html?",p.path,re.I) and designation in reference
                or re.search(r"/(?:objects?|identifications?|discovery-circumstances)/[^/]+",p.path,re.I)
                and any(c.isdigit() for c in p.path.rsplit("/",1)[-1])):
            return True
    return False


def _check(value):
    out = _fields(value, {"status","evidence","checked_at","source_date"}, "查重")
    if out.get("status") not in ("clear","match","unknown"):
        raise ValueError("查重状态须为 clear、match 或 unknown")
    if out["status"] != "unknown" or "evidence" in out:
        out["evidence"] = _string(out.get("evidence"),"查重来源或回执")
    for field in ("checked_at","source_date"):
        if field in out:
            out[field] = _date(out[field])
    return out


def _same_exposure(measurement_time, epoch, epochs):
    reference = epoch["exposure_jd_utc"]
    if reference is None:
        raise ValueError("缺少原曝光时刻，无法核对独立天测中点")
    # Account for both long integrations and the actual precision of the MPC decimal day.
    raw_day = epoch["original_mpc80"][15:32].strip().split()
    rounding = 0.0
    if raw_day and re.fullmatch(r"\d{2}\.\d+",raw_day[-1]):
        rounding = 43200 * 10 ** -len(raw_day[-1].split(".")[1])
    half_exposure = float(epoch.get("exptime") or 0) / 2
    tolerance = max(60.0, half_exposure+2, rounding+2)
    seconds = abs(measurement_time-reference)*86400
    if seconds>tolerance:
        raise ValueError(f"独立天测中点与该曝光相差 {seconds:.1f} 秒，请核对绑定的历元")
    for other in epochs.values():
        t = other["exposure_jd_utc"]
        if t is None or other["obs_code"]!=epoch["obs_code"] or abs(reference-t)*86400<2:
            continue
        if abs(measurement_time-t)*86400+2<seconds:
            raise ValueError("独立天测中点更接近另一条曝光，请核对历元 ID")


def validate(records, item, *, group=None):
    """Validate facts only; caller owns persistence. Partial measurement drafts are allowed."""
    return _validate(records,item,group)


def _validate(records,item,group,time_warnings=None):
    if records is None:
        records = {}
    facts = _fields(records, {"measurements","linkage","discovery","events"}, "署名事实")
    epochs = {p["id"]: p for p in _epochs(item, group)}
    measurements = _fields(facts.get("measurements", {}), set(epochs), "实测历元 ID")
    if len(measurements) > 5000:
        raise ValueError("单次登记测量过多")
    for key, entry in list(measurements.items()):
        m = _fields(entry, _MANUAL, "独立测量")
        for field in ("name","image","method","astCat"):
            if field in m:
                m[field] = _string(m[field],field)
        if "measured_at" in m:
            m["measured_at"] = _date(m["measured_at"])
        for field, lo, hi in (("ra",0,360),("dec",-90,90),("jd_utc",2_000_000,3_000_000)):
            if field in m:
                v = m[field]
                if (type(v) not in (int,float) or not math.isfinite(v) or not lo <= v <= hi
                        or (field=="ra" and v==360)):
                    raise ValueError(f"{field} 数值或单位无效")
        if "jd_utc" in m:
            try:
                _same_exposure(m["jd_utc"],epochs[key],epochs)
            except ValueError as exc:
                if time_warnings is None:
                    raise
                time_warnings[key] = str(exc)
        for lib in ("itf","published"):
            if lib in m:
                m[lib] = _check(m[lib])
        if epochs[key]["source"] == "itf" and m.get("itf", {}).get("status") == "clear":
            raise ValueError("该观测直接来自 ITF，不能登记为无 ITF 重复")
        if epochs[key]["source"] == "mpc_published" and m.get("published", {}).get("status") == "clear":
            raise ValueError("该观测已在 MPC 发表，不能登记为发表库无重复")
        measurements[key] = m
    contributions = {}
    for role in ("linkage","discovery"):
        entry = _fields(facts.get(role, {}), {"name","evidence","prior","identified_at"}, LABELS[role])
        for field in ("name","evidence"):
            if field in entry:
                entry[field] = _string(entry[field],field)
        if "prior" in entry:
            entry["prior"] = _check(entry["prior"])
        if "identified_at" in entry:
            entry["identified_at"] = _date(entry["identified_at"])
        contributions[role] = entry
    events = facts.get("events", [])
    if not isinstance(events, list) or len(events)>1000:
        raise ValueError("无效的署名事件清单")
    normalized = []
    for raw in events:
        event = _fields(raw, {"kind","date","date_basis","checked_at","discovery_date","publication_date",
                              "obs_code","reference","name","party","designation","epochs"}, "事件")
        kind = event.get("kind")
        if kind not in EVENTS:
            raise ValueError("未知的署名事件类型")
        official = kind.endswith("_credit")
        if official or kind in ("submitted","received") or "name" in event or "party" in event:
            event["name"] = _string(event.get("name"), "参与者姓名或组织")
            if event.get("party") not in ("team","external"):
                raise ValueError("事件参与者须明确为 team 或 external")
        if kind in ("designation","new_designation") or official or "designation" in event:
            event["designation"] = _string(event.get("designation"),"目标编号")
        ref = event["reference"] = _string(event.get("reference"), "登记依据")
        if official and not _mpc_credit_ref(ref,event["designation"]):
            raise ValueError("正式归属须登记可定位的 MPC/MPEC 公告、记录或回函")
        if kind=="new_designation" and not _mpc_credit_ref(ref,event["designation"],assigning=True):
            raise ValueError("本轨链获新编号须登记可定位的 MPC 编号分配证据")
        event["date"] = _date(event.get("date"))
        basis = event.get("date_basis","event")
        if basis not in ("event","discovery_observation","reference_checked"):
            raise ValueError("须区分事件日期、发现观测日期和核查日期")
        if basis=="discovery_observation" and kind!="discovery_credit":
            raise ValueError("只有发现归属事件可以使用发现观测日期")
        if kind=="new_designation" and basis!="event":
            raise ValueError("新编号事件须填写 MPC 分配日期")
        if "obs_code" in event and not re.fullmatch(r"[A-Za-z0-9]{3}",str(event["obs_code"])):
            raise ValueError("请填写三位 MPC 台站代码")
        for field in ("checked_at","discovery_date","publication_date"):
            if event.get(field) is not None:
                event[field] = _date(event[field])
        if "epochs" in event or kind in ("measurement_credit","correction_credit"):
            ids = event.get("epochs")
            if (not isinstance(ids,list) or not ids or not all(isinstance(k,str) and k in epochs for k in ids)
                    or len(ids)!=len(set(ids))):
                raise ValueError("请指定互不重复的实测历元 ID")
            if kind in ("measurement_credit","correction_credit") and event.get("obs_code") and any(
                    epochs[k]["obs_code"]!=event["obs_code"] for k in ids):
                raise ValueError("MPC 天测归属记录与所选历元的台站不一致")
        normalized.append(event)
    return {"measurements":measurements,**contributions,"events":normalized}


def _role(status, reason, name="", evidence=(), attribution="unknown"):
    return {"status":status, "reason":reason, "name":name, "evidence":list(dict.fromkeys(evidence)),
            "attribution":attribution}


def _measurement(epoch, facts, rejected):
    source = epoch["source"]
    if rejected:
        return _role("not_applicable","候选已排除，当前没有可归属到该天体的测量。")
    checks = list(epoch["report_checks"].values())
    refs = [c["evidence"] for c in checks if c.get("evidence")]
    if epoch["already_reported"]=="yes":
        if facts and all(field in facts for field in _MEASURED):
            return _role("pending","原图复测对应已报曝光，待具名的 MPC 更正测量归属记录。",
                         facts["name"],[facts["image"],facts["method"],*refs],"team")
        return _role("not_applicable","同一曝光已有观测记录，保留原测量归属。",
                     evidence=refs)
    if not facts:
        if source == "ps1":
            return _role("not_applicable","此处沿用 DR2 星表坐标。独立原图复测须另存实测值和查重依据。",
                         evidence=[epoch["id"]])
        return _role("pending","待登记原图、独立定心与天测人员，以及逐观测 ITF 和已发表观测查重。")
    missing = [k for k in _MEASURED if k not in facts]
    if missing:
        return _role("pending","独立天测记录待补全（"+", ".join(missing)+"）。",evidence=refs)
    if not all(c.get("status")=="clear" for c in checks):
        return _role("pending","已登记原图天测，仍需完成 ITF 和 MPC 已发表观测两项查重。",
                     evidence=[facts["image"],*refs])
    return _role("supported","原图、独立测量和两项逐观测查重均有人工登记，可列为测量者候选。",
                 facts["name"],[facts["image"],facts["method"],*refs],"team")


def _aggregate(measured):
    supported = [r for r in measured if r["status"] in ("supported","confirmed")]
    if supported:
        names = list(dict.fromkeys(r["name"] for r in supported if r["name"]))
        status = "confirmed" if any(r["status"]=="confirmed" for r in supported) else "supported"
        return _role(status, f"{len(supported)} 条观测有团队天测署名依据，详见各历元。",
                     "、".join(names),[s for r in supported for s in r["evidence"]],"team")
    if any(r["status"]=="pending" for r in measured):
        return _role("pending","至少一个历元待补独立天测与查重记录。")
    external = [r for r in measured if r.get("attribution")=="external"]
    if external:
        names = "、".join(dict.fromkeys(r["name"] for r in external))
        return _role("not_applicable","已有测量归属明确列名外部人员或机构。",names,
                     [ref for r in external for ref in r["evidence"]],"external")
    return _role("not_applicable","当前各历元没有可作为团队新增天测署名的观测。")


def _apply_official(role, events):
    if not events:
        return role
    # Keep both parties visible on shared credit or successive official events.
    team = [e for e in events if e["party"]=="team"]
    external = [e for e in events if e["party"]=="external"]
    if team and external:
        our_refs = {e["reference"] for e in team}
        their_refs = {e["reference"] for e in external}
        if our_refs.isdisjoint(their_refs):
            names = "、".join(dict.fromkeys(e["name"] for e in events))
            return _role("pending","归属记录对团队与外部列名的证据不一致，待核对是否共同署名或已更正。",
                         names,[e["reference"] for e in events])
    named = team or events
    names = "、".join(dict.fromkeys(e["name"] for e in named))
    refs = [e["reference"] for e in named]
    if team:
        return _role("confirmed","所登记的 MPC 归属记录明确列名。",names,refs,"team")
    return _role("not_applicable","所登记的 MPC 归属记录列名为外部人员或机构。",names,refs,"external")


def _provenance(epoch, events):
    facts = epoch["facts"]
    itf = facts.get("itf",{"status":"unknown"})
    published = facts.get("published",{"status":"unknown"})
    if epoch["source"]=="itf":
        itf = {**itf,"status":"match","evidence":epoch["source_url"]}
    elif epoch["source"]=="mpc_published":
        published = {**published,"status":"match","evidence":epoch["source_url"]}
    checks = {itf["status"],published["status"]}
    local = [e for e in events if epoch["id"] in e.get("epochs",())]
    original_names = [e["name"] for e in local if e["kind"]=="measurement_credit" and
                      (e["party"]=="external" or "match" in checks)]
    sent = [e for e in local if e["kind"]=="submitted"]
    receipts = [e for e in local if e["kind"] in ("received","accepted")]
    by_time = lambda e: _time_key(e["date"])
    last_sent = max(sent,key=by_time,default={})
    last_receipt = max(receipts,key=by_time,default={})
    original_sent = max((e for e in sent if e.get("party")=="external"),key=by_time,default={})
    def event_date(kind):
        matching = [e for e in local if e["kind"]==kind and e.get("date_basis","event")=="event"]
        return max(matching,key=by_time,default={}).get("date","")
    return {"already_reported":"yes" if "match" in checks else "no_match" if checks=={"clear"} else "unknown",
            "report_checks":{"itf":itf,"published":published},"original_measurer":"、".join(dict.fromkeys(original_names)),
            "original_submitter":original_sent.get("name",""),"original_submitted_at":original_sent.get("date",""),
            "published_at":event_date("published") or published.get("source_date",""),
            "archived_at":event_date("archived") or itf.get("source_date",""),
            "measured_at":facts.get("measured_at",""),"submitter":last_sent.get("name",""),
            "submitted_at":last_sent.get("date",""),"receipt":last_receipt.get("reference",""),
            "receipt_at":last_receipt.get("date",""),"events":local}


def assess(item, records=None, *, group=None):
    """Assess this team's evidence. MPC attributions are explicit, user-recorded facts."""
    # Older saved drafts predate the exposure check. Show them for correction
    # without allowing a mismatched measurement to establish a new attribution.
    time_warnings = {}
    facts = _validate(records,item,group,time_warnings)
    epochs = _epochs(item,group)
    events = facts["events"]
    official = [e for e in events if e["kind"].endswith("_credit")]
    status = item.get("status","")
    known = status in ("known","known_match","local_known")
    control = any(obj.get("field_role")=="control" or obj.get("is_control") is True or
                  obj.get("known_control") is True or obj.get("role")=="control" for obj in (item,group or {}))
    artifact = status in ("rejected","rejected_artifact","pixel_vetoed") or (
        item.get("follow_up") or {}).get("status")=="rejected_artifact"
    rejected = artifact or status=="mixed_known"
    for epoch in epochs:
        key = epoch["id"]
        epoch["facts"] = facts["measurements"].get(key,{})
        epoch.update(_provenance(epoch,events))
        m = epoch["facts"]
        r = _measurement(epoch,m,artifact)
        repeated = epoch["already_reported"]=="yes"
        remeasured = all(k in m for k in _MEASURED)
        correction = repeated and remeasured
        epoch["measurement_kind"] = ("correction" if correction else "original_record" if repeated else
                                     "independent" if remeasured else "unverified")
        epoch["remeasurer"] = m.get("name","") if m.get("method") and m.get("image") else ""
        if key in time_warnings:
            epoch["time_warning"] = time_warnings[key]
            epoch["measurement"] = _role("pending",time_warnings[key],epoch["remeasurer"])
            epoch["counts_as_new_observation"] = False
            continue
        event_kind = "correction_credit" if correction else "measurement_credit"
        notices = [e for e in official if e["kind"]==event_kind and key in e["epochs"]]
        eligible = []
        for e in notices:
            if e["party"]=="external":
                eligible.append(e)
            elif not artifact and remeasured and e["name"].casefold()==m["name"].casefold():
                if correction or r["status"]=="supported":
                    eligible.append(e)
        credited = _apply_official(r,eligible)
        if correction and credited["attribution"]=="team" and credited["status"]=="confirmed":
            credited["reason"] = "MPC 具名记录确认同一曝光的更正测量，保留原测量归属。"
            credited["evidence"] = list(dict.fromkeys(r["evidence"]+credited["evidence"]))
            epoch["correction_receipts"] = [e for e in eligible if e["party"]=="team"]
        epoch["measurement"] = credited
        epoch["counts_as_new_observation"] = (not repeated and credited["attribution"]=="team" and
                                              credited["status"] in ("confirmed","supported"))
    measurement = _aggregate([p["measurement"] for p in epochs])
    nights = {e["night"] for e in epochs if e["night"]}
    catalog_only = bool(epochs) and all(e["source"] in ("ps1","itf","mpc_published") for e in epochs)
    new_astrometry = any(e["counts_as_new_observation"] for e in epochs)
    evidence = facts["linkage"]
    prior = evidence.get("prior",{})
    if rejected or control or known:
        reason = ("候选已排除或混合了不同天体。" if rejected else
                  "已知目标对照用于验证流程。" if control else "已有已知天体匹配。")
        discovery = _role("not_applicable",reason)
    elif catalog_only and not new_astrometry:
        discovery = _role("not_applicable","输入来自已有星表或短轨。现有贡献可评估链接，尚无团队新增实测依据。")
    else:
        discovery = _role("pending","需核对观测弧、独立观测、既有记录与 MPC 发现归属。")
        claim = facts["discovery"]
        if (len(nights)>=2 and status=="confirmed_unmatched" and claim.get("name") and claim.get("evidence")
                and claim.get("prior",{}).get("status")=="clear"
                and new_astrometry):
            discovery = _role("supported","已登记潜在发现贡献及独立天测、既有记录查重，发现归属待 MPC 确认。",
                              claim["name"],[claim["evidence"],claim["prior"]["evidence"]],"team")
    if rejected or control:
        linkage = _role("not_applicable","当前为已知目标对照或已排除候选。")
    elif len(nights)<2:
        linkage = _role("not_applicable","当前测量仅构成单夜或无有效历元。")
    elif prior.get("status")=="match":
        linkage = _role("not_applicable","查到相同的已有关联。",evidence=[prior["evidence"]])
    elif known and not evidence:
        linkage = _role("not_applicable","已匹配已知目标，当前未记录独立的新关联。")
    elif evidence.get("name") and evidence.get("evidence") and prior.get("status")=="clear":
        linkage = _role("supported","已登记跨夜关联的完成人、轨链证据和既有关联查重。",
                        evidence["name"],[evidence["evidence"],prior["evidence"]],"team")
    else:
        linkage = _role("pending","有跨夜轨链，待核实关联完成人、已有链接与提交依据。")
    roles = {"discovery":discovery,"linkage":linkage,"measurement":measurement}
    for key in ("discovery","linkage"):
        notices = [e for e in official if e["kind"]==key+"_credit" and
                   (e["party"]=="external" or not (control or rejected))]
        roles[key] = _apply_official(roles[key],notices)
    submissions = [e for e in events if e["kind"] in ("submitted","received")]
    if submissions:
        last = max(enumerate(submissions),key=lambda pair:(_time_key(pair[1]["date"]),pair[0]))[1]
        submitter = _role("supported","提交者依据具名的发送记录或收件回执登记。",
                          last["name"],[last["reference"]],last["party"])
    else:
        submitter = _role("pending","尚无具名提交记录或收件回执。")
    return {"roles":roles,"submitter":submitter,"epochs":epochs,"events":events,"official":official,
            "facts":facts}


def filter_match(assessment, role=None, status=None):
    if role not in (None,"","all",*ROLES) or status not in (None,"","all",*STATUSES):
        raise ValueError("无效的署名角色或状态")
    statuses = assessment["roles"]
    selected = [statuses[role]] if role in statuses else statuses.values()
    if not status or status=="all":
        return True
    return any(r["status"]==status for r in selected)
