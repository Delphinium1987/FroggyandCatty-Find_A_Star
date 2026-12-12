"""Heliocentric ICRS two-body astrometry. Units are AU, TDB days and degrees."""

from functools import lru_cache
import math

import archive  # initialize the project-local science runtime
import erfa
import numpy as np
from astropy import units as u
from astropy.coordinates import EarthLocation
from astropy.time import Time
from scipy.optimize import least_squares


MU = 0.0002959122082855911
LIGHT_SPEED = 173.14463267424  # au/day
ARCSEC = 206264.80624709636
# MPC ObsCodes, east longitude degrees, rho*cos(phi'), rho*sin(phi').
# Also distributed with Find_Orb: github.com/Bill-Gray/find_orb/blob/master/ObsCodes.htm
SITES = {
    "F51": (203.74409, .936241, .351543), "F52": (203.74409, .936239, .351545),
    "G96": (249.21128, .845107, .533611), "703": (249.26736, .845311, .533211),
    "I41": (243.14022, .836322, .546875), "W84": (289.19358, .865572, -.499793),
    "T05": (203.74299, .936236, .351547), "T08": (204.42395, .943290, .332467),
    "500": (0, 0, 0),
}


def station_state(jd_utc_array, obs_code):
    """Observer heliocentric position/velocity at reception, in equatorial ICRS."""
    if obs_code not in SITES:
        raise ValueError(f"Unknown terrestrial observatory coordinates: {obs_code}")
    utc = Time(np.atleast_1d(jd_utc_array), format="jd", scale="utc")
    tdb = utc.tdb
    heliocentric, _ = erfa.epv00(tdb.jd1, tdb.jd2)
    pos, vel = heliocentric["p"].copy(), heliocentric["v"].copy()
    if obs_code != "500":
        lon, cosphi, sinphi = SITES[obs_code]
        angle = math.radians(lon)
        itrs = 6378137 * np.array([cosphi * math.cos(angle), cosphi * math.sin(angle), sinphi])
        location = EarthLocation.from_geocentric(*itrs, unit=u.m)
        station_pos, station_vel = location.get_gcrs_posvel(utc)
        pos += station_pos.xyz.to_value(u.au).T
        vel += station_vel.xyz.to_value(u.au / u.day).T
    return np.asarray(tdb.jd), pos, vel


@lru_cache(maxsize=256)
def _station_batch(code, dates):
    return station_state(dates, code)


def geometry(jd, codes):
    """Batch calculations by station and unique exposure epochs."""
    jd, codes = np.asarray(jd), np.asarray(codes)
    times, pos, vel = np.empty(len(jd)), np.empty((len(jd), 3)), np.empty((len(jd), 3))
    for code in np.unique(codes):
        mask = codes == code
        dates, ix = np.unique(jd[mask], return_inverse=True)
        t, p, v = _station_batch(str(code), tuple(dates))
        times[mask], pos[mask], vel[mask] = t[ix], p[ix], v[ix]
    return times, pos, vel


def direction(ra, dec):
    a, d = np.radians(ra), np.radians(dec)
    return np.stack([np.cos(a) * np.cos(d), np.sin(a) * np.cos(d), np.sin(d)], axis=-1)


def unit(x):
    return x / np.linalg.norm(x, axis=-1, keepdims=True)


def _stumpff(z):
    c = .5 - z / 24 + z*z/720
    s = 1/6 - z / 120 + z*z/5040
    pos, neg = z > 1e-4, z < -1e-4
    root = np.sqrt(z[pos])
    c[pos], s[pos] = 2*(np.sin(root/2)/root)**2, (root-np.sin(root))/root**3
    root = np.sqrt(-z[neg])
    c[neg], s[neg] = 2*(np.sinh(root/2)/root)**2, (np.sinh(root)-root)/root**3
    return c, s


def propagate(state, days):
    """Universal-variable f/g solution, broadcasting over states or epoch offsets."""
    state = np.asarray(state, dtype=float)
    dt = np.atleast_1d(days)
    r0, v0 = state[..., :3], state[..., 3:]
    r = np.linalg.norm(r0, axis=-1)
    dot = np.sum(r0*v0, axis=-1)/np.sqrt(MU)
    alpha = 2/r - np.sum(v0*v0, axis=-1)/MU
    chi = np.sqrt(MU)*dt/r
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        for _ in range(32):
            z = alpha*chi**2
            c, s = _stumpff(z)
            f = dot*chi**2*c + (1-alpha*r)*chi**3*s + r*chi - np.sqrt(MU)*dt
            df = dot*chi*(1-z*s) + (1-alpha*r)*chi**2*c + r
            step = np.clip(f/df, -10., 10.)
            chi -= step
            if np.all((np.abs(step)<1e-12) | ~np.isfinite(step)):
                break
        chi = np.where(np.abs(step) < 1e-9, chi, np.nan)
        z = alpha*chi**2
        c, s = _stumpff(z)
        f, g = 1-chi**2*c/r, dt-chi**3*s/np.sqrt(MU)
        pos = f[..., None]*r0 + g[..., None]*v0
        r1 = np.linalg.norm(pos, axis=-1)
        fdot, gdot = np.sqrt(MU)*chi*(z*s-1)/(r1*r), 1-chi**2*c/r1
        return np.concatenate([pos, fdot[..., None]*r0 + gdot[..., None]*v0], axis=-1)


def sightlines(state, reference, times, observers):
    dt = times-reference
    path = propagate(state, dt)[..., :3]-observers
    for _ in range(2):
        path = propagate(state, dt-np.linalg.norm(path, axis=-1)/LIGHT_SPEED)[..., :3]-observers
    return unit(path)


def predict(orbit, jd_utc, obs_code):
    times, observers, _ = _station_batch(obs_code, (float(jd_utc),))
    vec = sightlines(orbit["state_vec"], orbit["epoch_jd_tdb"], times, observers)[0]
    if not np.all(np.isfinite(vec)):
        raise ValueError("Orbit could not be propagated to requested epoch")
    return float(np.degrees(np.arctan2(vec[1], vec[0])) % 360), float(np.degrees(np.arcsin(vec[2])))


def _elements(state):
    # Rotate from equatorial ICRS axes to the mean ecliptic of J2000.
    ob = np.radians(23.439291111)
    rot = np.array([[1,0,0], [0,np.cos(ob),np.sin(ob)], [0,-np.sin(ob),np.cos(ob)]])
    r, v = rot@state[:3], rot@state[3:]
    radius = np.linalg.norm(r)
    a = 1/(2/radius - np.dot(v,v)/MU)
    h = np.cross(r, v)
    nh = np.linalg.norm(h)
    if not nh:
        return None
    h /= nh
    ev = np.cross(v,h)*nh/MU-r/radius
    e = np.linalg.norm(ev)
    if a <= 0 or e >= .99:
        return None
    node = np.array([-h[1],h[0],0.])
    node = unit(node) if np.linalg.norm(node)>1e-12 else np.array([1.,0.,0.])
    peri = ev/e if e>1e-12 else node
    omega = np.arctan2(np.dot(np.cross(node,peri),h), np.dot(node,peri))
    nu = np.arctan2(np.dot(np.cross(peri,r),h), np.dot(peri,r))
    eccentric = np.arctan2(np.sqrt(1-e*e)*np.sin(nu), e+np.cos(nu))
    return {"a": float(a), "e": float(e), "q": float(a*(1-e)),
            "i": float(np.degrees(np.arccos(np.clip(h[2],-1,1)))),
            "Omega": float(np.degrees(np.arctan2(node[1],node[0]))%360),
            "omega": float(np.degrees(omega)%360), "M0": float(np.degrees(eccentric-e*np.sin(eccentric))%360)}


def tangent_basis(sky):
    ra = np.arctan2(sky[:,1],sky[:,0])
    east = np.column_stack((-np.sin(ra),np.cos(ra),np.zeros_like(ra)))
    return east, np.cross(sky,east)


def _gauss_seeds(sky, times, observer, reference):
    """Classical three-direction Gauss polynomial, used as alternative IOD seeds."""
    # Pick widely separated directions; near-coplanarity can make this system singular.
    j = np.argmin(abs(times-(times[0]+times[-1])/2))
    if j==0 or j==len(times)-1:
        return
    take = [0,j,-1]
    los, sites = sky[take],observer[take]
    t1,t3 = times[0]-times[j],times[-1]-times[j]
    if min(-t1,t3)<.5:
        return
    interval = t3-t1
    c1,c3 = t3/interval,-t1/interval
    b1,b3 = c1*(interval**2-t3**2)/6,c3*(interval**2-t1**2)/6
    matrix = np.column_stack((los[0],-los[1],los[2]))
    if np.linalg.cond(matrix)>1e10:
        return
    offset = np.linalg.solve(matrix,sites[1]-c1*sites[0]-c3*sites[2])
    scale = np.linalg.solve(matrix,-MU*(b1*sites[0]+b3*sites[2]))
    # rho2 = A + B / |r2|^3, combined with |r2|^2 = |R2 + rho2*u2|^2.
    A,B,E = offset[1],scale[1],np.dot(sites[1],los[1])
    p = -(A*A+2*A*E+np.dot(sites[1],sites[1]))
    q = -2*B*(A+E)
    for root in np.roots([1.,0.,p,0.,0.,q,0.,0.,-B*B]):
        if abs(root.imag)>1e-7 or not .05<root.real<200:
            continue
        invr3 = 1/root.real**3
        rho = (offset+scale*invr3)/[c1+MU*b1*invr3,1.,c3+MU*b3*invr3]
        if np.any(rho<=0):
            continue
        positions = sites + rho[:,None]*los
        g1,g3 = t1-MU*t1**3*invr3/6,t3-MU*t3**3*invr3/6
        f1,f3 = 1-MU*t1**2*invr3/2,1-MU*t3**2*invr3/2
        denom = f1*g3-f3*g1
        if abs(denom)<1e-8:
            continue
        vel = (-f3*positions[0]+f1*positions[2])/denom
        if np.dot(vel,vel)>=2*MU/root.real:
            continue
        state = propagate(np.r_[positions[1],vel],reference-times[j]+rho[1]/LIGHT_SPEED)[0]
        if np.all(np.isfinite(state)):
            yield state


def fit(epochs, reference, seed):
    times, obs, _ = geometry([e["jd_utc"] for e in epochs],[e["obs_code"] for e in epochs])
    sky = direction([e["ra_deg"] for e in epochs], [e["dec_deg"] for e in epochs])
    east, north = tangent_basis(sky)

    def errors(state):
        line = sightlines(state, reference, times, obs)
        front = np.sum(line*sky,axis=1)
        err = np.stack((np.arctan2(np.sum(line*east, axis=1),front),
                        np.arctan2(np.sum(line*north, axis=1),front)),axis=1)*ARCSEC
        return np.nan_to_num(err.ravel(), nan=1e9)

    initial = min((seed,*_gauss_seeds(sky,times,obs,reference)),key=lambda x:np.linalg.norm(errors(x)))
    result = least_squares(errors, initial, x_scale=[1,1,1,.01,.01,.01], max_nfev=80)
    per_epoch = np.linalg.norm(result.fun.reshape(-1,2),axis=1)
    rms = np.sqrt(np.mean(per_epoch**2))
    if not result.success or rms>1 or per_epoch.max()>2 or np.linalg.matrix_rank(result.jac)<6:
        return None
    elements = _elements(result.x)
    if elements is None:
        return None
    # Local linear uncertainty only. A short-arc orbit may be multimodal.
    sigma = max(.35, np.linalg.norm(result.fun)/np.sqrt(max(1,len(result.fun)-6)))
    jac_inv = np.linalg.pinv(result.jac)
    cov = (jac_inv@jac_inv.T)*sigma**2
    orbit = dict(elements, epoch_jd_tdb=float(reference), state_vec=result.x.tolist(),
                 covariance=cov.tolist(), model="heliocentric-two-body-ICRS-light-time")
    return dict(epochs=epochs, orbit=orbit, rms=float(rms), max_res=float(per_epoch.max()),
                residuals=per_epoch.tolist(), precovered=[])
