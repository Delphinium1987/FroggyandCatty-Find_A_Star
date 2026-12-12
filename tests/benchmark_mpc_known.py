"""Blind real-observation injection benchmark. Run with --fetch once, then replay offline."""

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
import hashlib
import itertools
import json
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import catalog_sources as catalog
import link_engine
import orbit_fit
import store
import numpy as np


ROOT = store.DATA / "validation" / "mpc-known-100"
URL = "https://data.minorplanetcenter.net/api/get-obs"


def fingerprint(value):
    return hashlib.sha256(value.encode()).hexdigest()


def select():
    matches = {}
    for path in sorted((store.DATA/"observation-index").glob("ps1-*")):
        group = store.group(path.name)
        for c in group.get("candidates", []):
            if c.get("status") != "known_match":
                continue
            match = re.match(r"^\((\d+)\)", c["verification"]["matched_object"])
            if match:
                number = match.group(1)
                matches.setdefault(number, group["night"])
    return [[n,matches[n]] for n in sorted(matches,key=lambda n:fingerprint("mpc-real-1:"+n))[:100]]


def clip(number, anchor, lines):
    by_day = defaultdict(lambda:defaultdict(list))
    for line in lines:
        if len(line)!=80 or line[77:80] not in orbit_fit.SITES or line[77:80]=="500":
            continue
        if not "2009 06" <= line[15:22] <= "2015 03":
            continue
        if not line[15:19].isdigit():
            continue
        try:
            p = catalog.itf_point(line)
        except (ValueError,OverflowError):
            continue
        if p and "2009-06-01"<=p[4]<="2015-03-01":
            by_day[date.fromisoformat(p[4])][p[3]].append((p[5],line))
    groups = {}
    for night, stations in by_day.items():
        choices = []
        for series in stations.values():
            series = sorted(set(series))
            # Keep a deterministic compact local tracklet, no fitted/ephemeris information.
            for ix, (t0, _) in enumerate(series):
                seq = []
                for jd, raw in series[ix:]:
                    if jd-t0>=.25:
                        break
                    if not seq or jd-seq[-1][0]>2/86400:
                        seq.append((jd,raw))
                if len(seq)>4:
                    seq = [seq[k] for k in np.linspace(0,len(seq)-1,4,dtype=int)]
                choices.append(seq)
        groups[night] = max(choices,key=lambda seq:(len(seq), seq[-1][0]-seq[0][0], seq[0][1][77:80]))
    nights = sorted(groups)
    triads = []
    for k,a in enumerate(nights):
        following = [d for d in nights[k+1:] if d-a<=timedelta(days=19)]
        for b,c in itertools.combinations(following,2):
            if (c-a).days<3:
                continue
            ns = [a,b,c]
            npair = sum(len(groups[d])>=2 for d in ns)
            triads.append((npair>=2,min(abs((d-anchor).days) for d in ns),-npair,ns))
    eligible = [t for t in triads if t[0]]
    rows = []
    if eligible:
        _,_,_,ns = min(eligible, key=lambda t:t[1:])
        rows = [raw for d in ns for _,raw in groups[d]]
    return {"number":number,"anchor":str(anchor),"supported_nights":len(groups),
            "three_in_window":bool(triads),"eligible":bool(eligible),"observations":rows}


def fetch(target):
    number, anchor = target
    dest = ROOT/"sources"/(number+".json")
    if dest.is_file() and "error" not in store.read_json(dest):
        return
    try:
        req = Request(URL, method="GET",data=json.dumps({"desigs":[number],"output_format":["OBS80"]}).encode(),
                      headers={"Content-Type":"application/json","User-Agent":"PS1-Asteroid-Workbench/2"})
        for attempt in range(3):
            try:
                with urlopen(req,timeout=30) as handle:
                    raw = handle.read(8_000_001)
                    if len(raw)>8_000_000:
                        raise ValueError("Per-object 8 MB cap reached")
                break
            except HTTPError as exc:
                if attempt==2 or exc.code not in {429,500,502,503,504}:
                    raise
                time.sleep(min(30,max(2**attempt,int(exc.headers.get("Retry-After",0) or 0))))
        data = clip(number,date.fromisoformat(anchor),json.loads(raw)[0]["OBS80"].splitlines())
        data["response_bytes"] = len(raw)
    except (OSError,ValueError,KeyError,IndexError) as exc:
        data = {"number":number,"anchor":anchor,"error":str(exc)}
    store.atomic_json(dest,data)


def benchmark(targets):
    entries, point_truth = [],{}
    inputs = []
    for n,_ in targets:
        path = ROOT/"sources"/(n+".json")
        entry = store.read_json(path) if path.exists() else {"number":n,"error":"no response"}
        entries.append(entry)
        for original in entry.get("observations",[]):
            group = fingerprint(n+"|"+original[15:25]+"|"+original[77:80])[:7]
            anon = "     "+group+original[12:]
            row = dict(zip(catalog.COLUMNS.split(","),catalog.itf_point(anon)))
            inputs.append(row)
            point_truth[row["det_id"]] = n
    if not inputs:
        raise ValueError("No measured inputs; inspect the recorded API errors")
    # Start a 21-day window at every selected arc's earliest night. All pooled objects
    # in the date range compete, with no use of truth labels by the linker.
    starts = set()
    for entry in entries:
        if entry.get("eligible"):
            begin = min(catalog.itf_point(line)[4] for line in entry["observations"])
            starts.add(date.fromisoformat(begin))
    fits = {}
    for start in sorted(starts):
        stop = start+timedelta(days=20)
        rows = [r for r in inputs if start.isoformat()<=r["night"]<=stop.isoformat()]
        for regime in link_engine.GRIDS:
            for f in link_engine.search(rows,regime):
                key = frozenset(r["det_id"] for r in f["epochs"])
                if key not in fits or fits[key]["rms"]>f["rms"]:
                    fits[key] = f
    # As for operational candidates, suppress hypotheses strictly contained in a longer fit.
    fixes = [f for ids,f in fits.items() if not any(ids<other for other in fits)]
    recovered,three,rms,mixed = set(),set(),[],[]
    by_object = {}
    for f in fixes:
        names = {point_truth[r["det_id"]] for r in f["epochs"]}
        if len(names)>1:
            mixed.append({"numbers":sorted(names),"rms":f["rms"],"detections":
                          [r["det_id"] for r in f["epochs"]]})
            continue
        n = next(iter(names))
        recovered.add(n)
        obs_nights = len({r["night"] for r in f["epochs"]})
        if obs_nights>=3:
            three.add(n)
        rms.append(f["rms"])
        by_object[n] = max(by_object.get(n,(0,0)),(obs_nights,-f["rms"]))
    report = dict(selected=len(targets), downloaded=sum("error" not in e for e in entries),
          response_bytes=sum(e.get("response_bytes",0) for e in entries),
          any_three_nights=sum(e.get("supported_nights",0)>=3 for e in entries),
          three_in_window=sum(e.get("three_in_window",False) for e in entries),
          eligible=sum(e.get("eligible",False) for e in entries),observations=len(inputs),windows=len(starts),
          fits=len(fixes),pure_objects=len(recovered),three_night_objects=len(three),impure_fits=len(mixed),
          median_rms_arcsec=float(np.median(rms)) if rms else None,
          rms_under_06=sum(x<.6 for x in rms),errors={e["number"]:e["error"] for e in entries if "error" in e},
          missed=[e["number"] for e in entries if e.get("eligible") and e["number"] not in recovered],mixed=mixed,
          recovered={n:{"nights":v[0],"rms":-v[1]} for n,v in sorted(by_object.items())})
    store.atomic_json(ROOT/"result.json",report)
    print(json.dumps({k:v for k,v in report.items() if k!="recovered"}),flush=True)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fetch",action="store_true",help="Fetch missing public measurement histories")
    args = parser.parse_args()
    manifest = ROOT/"selection.json"
    if not manifest.exists():
        if not args.fetch:
            parser.error("Use --fetch to prepare the measured test set")
        store.atomic_json(manifest,select())
    targets = store.read_json(manifest)
    if args.fetch:
        with ThreadPoolExecutor(max_workers=2) as pool:
            for i,_ in enumerate(pool.map(fetch,targets),1):
                if i%10==0:
                    print(f"{i}/{len(targets)} histories checked",flush=True)
    benchmark(targets)
