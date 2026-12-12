"""Windowed HelioLinC-style state-space search and independent-epoch recovery."""

from collections import defaultdict

import orbit_fit as orbit
import numpy as np
from scipy.spatial import cKDTree


GRIDS = {
    "main-belt": (np.arange(1.8, 3.81, .2), (-.008, -.004, 0, .004, .008)),
    "near-earth": (np.arange(.85, 1.86, .1), (-.015, -.0075, 0, .0075, .015)),
    "outer": (np.r_[np.arange(4.5, 10.1, 1), np.geomspace(12, 65, 12)], (-.002, 0, .002)),
}
DEFAULT_PS1_PAIR_BUDGET = 1000


def _usable(rows):
    return [r for r in rows if r["obs_code"] in orbit.SITES
            and r.get("known_status") not in {"known","local_known","observed_known","retired_itf"}]


def _track(rows):
    rows = sorted(rows, key=lambda r: r["jd_utc"])
    days = np.array([r["jd_utc"] for r in rows])
    dt = days - np.mean(days)
    if np.ptp(days) >= .25 or np.min(np.diff(days)) <= 2/86400:
        return None
    sky = orbit.direction([r["ra_deg"] for r in rows], [r["dec_deg"] for r in rows])
    u = orbit.unit(np.mean(sky, axis=0))
    du = dt@sky/(dt@dt)
    du -= np.dot(u,du)*u
    predicted = orbit.unit(u+dt[:,None]*du)
    residual = np.linalg.norm(predicted-sky, axis=1)*orbit.ARCSEC
    if np.max(residual)>1.5 or not .5 <= np.linalg.norm(du)*orbit.ARCSEC/24 <= 300:
        return None
    return (rows, float(np.mean(days)), u, du)


def _anonymous_tracks(points, regime, wide):
    """Pair distinct exposures using their actual time interval; extend unique collinear triples."""
    from itertools import combinations
    points = sorted(points,key=lambda p:(p["jd_utc"],p["det_id"]))
    # Rates are for anonymous discovery seeds. ITF tracklets and forced recovery keep their own limits.
    max_hours,max_rate = (6.,300.) if wide else {"main-belt":(2.,100.),"outer":(6.,40.),"near-earth":(6.,300.)}[regime]
    times = np.array([r["jd_utc"] for r in points])
    xyz = orbit.direction([r["ra_deg"] for r in points],[r["dec_deg"] for r in points])
    exposures = []
    bounds = np.r_[0,np.flatnonzero(np.diff(times)>0)+1,len(times)]
    for left,right in zip(bounds,bounds[1:]):
        exposures.append((left,times[left],cKDTree(xyz[left:right])))
    adjacent = defaultdict(set)
    pairs = []
    for i,(left,t0,tree) in enumerate(exposures):
        for j in range(i+1,len(exposures)):
            right,t1,other = exposures[j]
            hours = (t1-t0)*24
            if hours > max_hours:
                break
            if hours < 1/60:
                continue
            radius = hours*max_rate/orbit.ARCSEC
            if np.any(tree.mins-other.maxes>radius) or np.any(other.mins-tree.maxes>radius):
                continue
            for before,after in enumerate(tree.query_ball_tree(other,radius)):
                a = left+before
                for offset in after:
                    b = right+offset
                    if np.linalg.norm(xyz[b]-xyz[a])*orbit.ARCSEC < .5*hours:
                        continue
                    pairs.append((a,b))
                    adjacent[a].add(b)
                    adjacent[b].add(a)
    covered = set()
    for a,b in sorted(pairs,key=lambda pair: times[pair[0]]-times[pair[1]]):
        if (a,b) in covered:
            continue
        by_epoch = defaultdict(list)
        for k in adjacent[a] & adjacent[b]:
            if not times[a]<times[k]<times[b]:
                continue
            fraction = (times[k]-times[a])/(times[b]-times[a])
            direction = orbit.unit(xyz[a]+fraction*(xyz[b]-xyz[a]))
            if np.linalg.norm(direction-xyz[k])*orbit.ARCSEC <= 1.5:
                by_epoch[times[k]].append(k)
        ids = [a,*sorted(ks[0] for ks in by_epoch.values() if len(ks)==1),b]
        track = _track([points[k] for k in ids])
        if track is None and len(ids)>2:
            ids = [a,b]
            track = _track([points[a],points[b]])
        if track:
            if len(ids)>2:
                covered.update(combinations(ids,2))
            yield track


def _tracklets(rows, regime="main-belt", wide=False):
    named, anonymous = defaultdict(list), defaultdict(list)
    for r in rows:
        key = (r["night"],r["obs_code"])
        if r.get("tracklet_id"):
            named[(key,r["source"],r["tracklet_id"])].append(r)
        else:
            anonymous[key].append(r)
    for members in named.values():
        if len(members)>=2:
            tr = _track(members)
            if tr:
                yield tr
    for points in anonymous.values():
        yield from _anonymous_tracks(points,regime,wide)


def _hypotheses(tracks, regime, reference, times, observer, vel):
    u = np.array([tr[2] for tr in tracks])
    du = np.array([tr[3] for tr in tracks])
    spans = np.array([tr[0][-1]["jd_utc"]-tr[0][0]["jd_utc"] for tr in tracks])
    dot = np.sum(observer*u, axis=1)
    perp2 = np.sum(observer**2,axis=1)-dot**2
    scale = max(1.,np.ptp(times)/4)
    best = {}
    radii, rates = GRIDS[regime]
    for distance in radii:
        for rate in rates:
            rh = distance + rate*(times-reference)
            disc = rh**2-perp2
            for sign in ((1,-1) if regime=="near-earth" else (1,)):
                rho = -dot + sign*np.sqrt(np.maximum(0,disc))
                valid = (disc>1e-12) & (rho>.001) & (rh>0)
                ix = np.flatnonzero(valid)
                if len(ix)<2:
                    continue
                r = observer[ix] + rho[ix,None]*u[ix]
                v = vel[ix] + rho[ix,None]*du[ix]
                radial = (rh[ix]*rate-np.sum(r*v,axis=1))/np.sum(r*u[ix],axis=1)
                v += radial[:,None]*u[ix]
                # Two marginal centroids can suggest an unbound instantaneous rate,
                # especially at 40 au. Retain seed uncertainty; the fitted orbit must be bound.
                v_sigma = .5*rho[ix]/(orbit.ARCSEC*spans[ix])
                bound = np.linalg.norm(v,axis=1) < np.sqrt(2*orbit.MU/rh[ix])+2*v_sigma
                ix, r, v = ix[bound], r[bound], v[bound]
                if len(ix)<2:
                    continue
                dt = reference-times[ix]+rho[ix]/orbit.LIGHT_SPEED
                states = orbit.propagate(np.column_stack([r,v]), dt)
                finite = np.all(np.isfinite(states),axis=1)
                ix, states = ix[finite], states[finite]
                if len(ix)<2:
                    continue
                coords = states.copy()
                coords[:,3:] *= scale
                tree = cKDTree(coords)
                # Scale the clustering radius to the observer-target distance (au).
                # Propagate noisy short-arc rates to the common epoch when clustering.
                rate_scale = 1.5*np.hypot(scale,reference-times[ix])*.5/(orbit.ARCSEC*spans[ix])
                tolerance = np.clip(rate_scale,.004,.015)*np.maximum(.12,rho[ix])
                for i, neighbors in enumerate(tree.query_ball_point(coords,tolerance)):
                    for j in neighbors:
                        if tolerance[j]>tolerance[i] or (tolerance[j]==tolerance[i] and j<=i):
                            continue
                        if abs(times[ix[j]]-times[ix[i]])<.75:
                            continue
                        a,b = sorted((int(ix[i]),int(ix[j])))
                        if tracks[a][0][0]["night"]==tracks[b][0][0]["night"]:
                            continue
                        error = np.linalg.norm(coords[i]-coords[j])/tolerance[i]
                        if error<=1 and ((a,b) not in best or error<best[a,b][0]):
                            best[a,b] = (error, (states[i]+states[j])/2)
    return best


def _exposure_used(row, epochs):
    # ITF and DR2 may contain the very same photons under different IDs.
    return any(r["obs_code"]==row["obs_code"] and abs(r["jd_utc"]-row["jd_utc"])<=2/86400
               for r in epochs)


class RecoveryIndex:
    """Hold per-observation directions and geometry once for all seeds in a window."""

    def __init__(self, detections):
        self.rows = _usable(detections)
        if self.rows:
            self.sky = orbit.direction([r["ra_deg"] for r in self.rows], [r["dec_deg"] for r in self.rows])
            self.times, self.obs, _ = orbit.geometry([r["jd_utc"] for r in self.rows],
                                                      [r["obs_code"] for r in self.rows])

    def extend(self, result):
        # A newly recovered night can move another night inside the search ellipse.
        # Each successful pass adds a previously unused epoch, so this terminates.
        while True:
            extended = self._recover_one(result)
            if extended is result:
                return result
            result = extended

    def _recover_one(self, result):
        if not self.rows:
            return result
        elements = result["orbit"]
        ref, state = elements["epoch_jd_tdb"], np.asarray(elements["state_vec"])
        predicted = orbit.sightlines(state,ref,self.times,self.obs)
        sep = np.linalg.norm(self.sky-predicted,axis=1)*orbit.ARCSEC
        close = [i for i in np.flatnonzero(sep<=30) if not _exposure_used(self.rows[i],result["epochs"])]
        if not close:
            return result
        # Project the covariance to each held-out epoch; apply a 3-sigma ellipse
        # plus a 0.35 arcsec centroid floor inside the 30-arcsec search cap.
        close = np.asarray(close)
        t, p, centers = self.times[close], self.obs[close], predicted[close]
        east, north = orbit.tangent_basis(centers)
        basis = np.stack([east,north],axis=1)
        diff = (self.sky[close]-centers)*orbit.ARCSEC
        offset = np.einsum("nij,nj->ni",basis,diff)
        jac = np.empty((len(close),2,6))
        for k, step in enumerate((1e-6,)*3+(1e-8,)*3):
            shifted = state.copy()
            shifted[k] += step
            delta = (orbit.sightlines(shifted,ref,t,p)-centers)*orbit.ARCSEC/step
            jac[:,:,k] = np.einsum("nij,nj->ni",basis,delta)
        cov = jac @ np.asarray(elements["covariance"]) @ np.swapaxes(jac,1,2) + np.eye(2)*.35**2
        d2 = np.sum(offset*np.linalg.solve(cov,offset[:,:,None])[:,:,0],axis=1)
        candidates = [self.rows[close[k]] for k in np.argsort(d2) if d2[k]<=9]
        # Keep ambiguous exposures out: one observation must not masquerade as two.
        for row in candidates:
            if _exposure_used(row,result["epochs"]):
                continue
            peers = [r for r in candidates if r is not row and _exposure_used(r,[row])]
            if peers:
                continue
            epochs = sorted(result["epochs"]+[row],key=lambda r:r["jd_utc"])
            fitted = orbit.fit(epochs,ref,result["orbit"]["state_vec"])
            if fitted:
                fitted["precovered"] = result["precovered"]+[row["det_id"]]
                return fitted
        return result


def precover(result, extra_detections):
    """Use external-window catalog rows, refitting each unique new exposure."""
    return RecoveryIndex(extra_detections).extend(result)


def _seeds(hypotheses, tracks):
    """Try mutually compatible triples first; two-night arcs can be poorly constrained."""
    adjacency = defaultdict(set)
    for a,b in hypotheses:
        adjacency[a].add(b)
        adjacency[b].add(a)
    for (a,b),(err,seed) in sorted(hypotheses.items(), key=lambda p:p[1][0]):
        for c in sorted(adjacency[a] & adjacency[b]):
            if c>b and len({tracks[k][0][0]["night"] for k in (a,b,c)})==3:
                yield (a,b,c), min((hypotheses[a,b],hypotheses[a,c],hypotheses[b,c]),
                                   key=lambda p:p[0])[1]
    for pair,(_,seed) in sorted(hypotheses.items(), key=lambda p:p[1][0]):
        yield pair,seed


def search(detections, regime="main-belt", *, on_tracklets=None, wide_pairs=False,
           ps1_pair_budget=DEFAULT_PS1_PAIR_BUDGET, stats=None):
    """Yield provisional fits with at least two tracklets and three days of arc."""
    if regime not in GRIDS:
        raise ValueError("Unknown distance regime: "+str(regime))
    if type(ps1_pair_budget) is not int or ps1_pair_budget < 0:
        raise ValueError("PS1 两夜种子定轨上限应为非负整数，0 表示不限")
    stats = {} if stats is None else stats
    stats.update(ps1_pair_fits=0, ps1_pairs_skipped=0)
    rows = _usable(detections)
    tracks = list(_tracklets(rows,regime,wide_pairs))
    if on_tracklets is not None:
        on_tracklets([tuple(r["det_id"] for r in tr[0]) for tr in tracks])
    if len(tracks)<2:
        return
    times, observer, vel = orbit.geometry([tr[1] for tr in tracks],
                                         [tr[0][0]["obs_code"] for tr in tracks])
    reference = float((max(times)+min(times))/2)
    hypotheses = _hypotheses(tracks,regime,reference,times,observer,vel)
    if not hypotheses:
        return
    recovery = RecoveryIndex(rows)
    accepted = {}
    for indexes,seed in _seeds(hypotheses,tracks):
        epochs = sorted((r for i in indexes for r in tracks[i][0]),key=lambda r:r["jd_utc"])
        ids = {r["det_id"] for r in epochs}
        if any(ids<=saved for saved in accepted):
            continue
        if epochs[-1]["jd_utc"]-epochs[0]["jd_utc"]<3:
            continue
        if len(indexes)==2 and any(r["source"]=="ps1" for r in epochs):
            if ps1_pair_budget and stats["ps1_pair_fits"] >= ps1_pair_budget:
                stats["ps1_pairs_skipped"] += 1
                continue
            stats["ps1_pair_fits"] += 1
        result = orbit.fit(epochs,reference,seed)
        if result:
            result = recovery.extend(result)
            key = frozenset(r["det_id"] for r in result["epochs"])
            if key not in accepted or result["rms"]<accepted[key]["rms"]:
                accepted[key] = result
    # Alternative overlapping hypotheses may be real ambiguities. Suppress strict subsets only.
    for ids,result in accepted.items():
        if not any(ids<other for other in accepted):
            yield result
