"""Repeatable independent two-body injection exercise; deliberately does not use a live catalog."""

from collections import Counter
import json
from pathlib import Path
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import link_engine
import orbit_fit
import numpy as np
from scipy.integrate import solve_ivp
from astropy.time import Time


def field(regime, field_id, count, rng):
    """Alternate stations; one night has only unpaired PS1 detections with unrelated object IDs."""
    start = 2456800.61 + 48*field_id
    ref, earth, earth_vel = orbit_fit.station_state([start],"500")
    axis = orbit_fit.unit(earth[0])
    transverse = orbit_fit.unit(earth_vel[0]-np.dot(earth_vel[0],axis)*axis)
    normal = np.cross(axis,transverse)
    nights = [0,5.1,11.05] if regime!="outer" else [0,16,38]
    dates = [(s,day+f) for day, s, frames in zip(nights, ("F51","F51","G96"),
              ([.0,.016,.034],[.0,.021],[.0,.019,.038])) for f in frames]
    times,pos,_ = orbit_fit.geometry([start+d for _,d in dates],[s for s,_ in dates])
    result,truth = [], {}
    for num in range(count):
        if regime=="main-belt":
            radius,rad_rate = rng.uniform(1.9,3.7),rng.uniform(-.002,.002)
        elif regime=="near-earth":
            radius,rad_rate = rng.uniform(1.13,1.76),rng.uniform(-.007,.007)
        else:
            radius,rad_rate = rng.uniform(6,52),rng.uniform(-.0008,.0008)
        lon,lat = rng.uniform(-.22,.22),rng.uniform(-.08,.08)
        rdir = orbit_fit.unit(axis+lon*transverse+lat*normal)
        inc = rng.uniform(-.35,.35)
        tang = np.cos(inc)*transverse+np.sin(inc)*normal
        tang = orbit_fit.unit(tang-rdir*np.dot(rdir,tang))
        initial = np.r_[radius*rdir, tang*np.sqrt(orbit_fit.MU/radius)*rng.uniform(.91,1.08)+rad_rate*rdir]
        def dynamics(t,y):
            return np.r_[y[3:],-orbit_fit.MU*y[:3]/np.linalg.norm(y[:3])**3]
        # Initial state defined the preceding (TDB) day, allowing positive light time.
        solution = solve_ivp(dynamics,(0,max(nights)+2),initial,method="DOP853",
                             rtol=1e-12,atol=1e-14,dense_output=True).sol
        before = times-ref[0]+1
        light = np.zeros(len(dates))
        for _ in range(4):
            line = solution(before-light)[:3].T-pos
            light = np.linalg.norm(line,axis=1)/orbit_fit.LIGHT_SPEED
        vectors = orbit_fit.unit(line)
        sigma = rng.uniform(.12,.28)
        east,north = orbit_fit.tangent_basis(vectors)
        vectors = orbit_fit.unit(vectors+(east*rng.normal(0,sigma,(len(dates),1))+
                                north*rng.normal(0,sigma,(len(dates),1)))/orbit_fit.ARCSEC)
        signal = f"S{field_id}-{num}"
        for i, ((site,day),vec) in enumerate(zip(dates,vectors)):
            jd = start+day
            night = Time(jd,format="jd").iso[:10]
            source = "ps1" if int(day)==int(nights[1]) else "itf"
            row = dict(source=source,night=night,jd_utc=jd,ra_deg=np.degrees(np.arctan2(vec[1],vec[0]))%360,
                       dec_deg=np.degrees(np.arcsin(vec[2])),obs_code=site,mag=20+rng.normal(0,.15),band="r")
            # Deliberately random opaque identifiers; truth stays outside the search input.
            row.update(det_id=rng.bytes(8).hex(),tracklet_id=None if source=="ps1" else f"{num}-{night}")
            result.append(row)
            truth[row["det_id"]] = signal
            if num%3==0 and int(day)==int(nights[2]):
                # A plausible neighboring short track, with independent positional and velocity offsets.
                fake = dict(row,det_id=rng.bytes(8).hex(),tracklet_id="decoy-"+row["tracklet_id"],
                            ra_deg=row["ra_deg"]+(25+200*(day-nights[2]))/3600)
                result.append(fake)
                truth[fake["det_id"]] = "decoy-"+signal
            if num%2==0 and source=="ps1":
                fake = dict(row,det_id=rng.bytes(8).hex(),dec_deg=row["dec_deg"]+rng.uniform(18,95)/3600)
                result.append(fake)
                truth[fake["det_id"]] = "orphan-"+fake["det_id"]
    rng.shuffle(result)
    return result,truth


def run(scale=1):
    rng = np.random.default_rng(421670)
    total = Counter()
    for regime, fields in (("main-belt",7),("near-earth",2),("outer",1)):
        summary = Counter()
        for i in range(fields):
            n = 10 if scale==1 else scale
            rows,truth = field(regime,i,n,rng)
            tic = time.perf_counter()
            found = list(link_engine.search(rows,regime))
            clean, three, false_three = set(),set(),0
            false = 0
            for fit in found:
                names = {truth[r["det_id"]] for r in fit["epochs"]}
                nights = {r["night"] for r in fit["epochs"]}
                if len(names)==1 and next(iter(names)).startswith("S"):
                    clean |= names
                    if len(nights)>=3:
                        three |= names
                else:
                    false += 1
                    false_three += len(nights)>=3
            summary.update(objects=n, detections=len(rows), fits=len(found), pure_objects=len(clean),
                           three_night_objects=len(three), impure_fits=false, impure_three_night=false_three,
                           runtime_seconds=round(time.perf_counter()-tic,3))
        total.update(summary)
        print(regime,json.dumps(summary),flush=True)
    print("total",json.dumps(total),flush=True)


if __name__=="__main__":
    run()
