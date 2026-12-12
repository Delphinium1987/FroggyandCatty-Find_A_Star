"""Blind point-source extraction and time-aware tracklet linking on native PS1 warps."""

import itertools
import math
import time
import uuid

import archive  # loads the project-local astronomy dependencies
import numpy as np
from astropy.io import fits
from scipy.ndimage import gaussian_filter, maximum_filter, uniform_filter
from scipy.spatial import cKDTree

import store


VERSION = "ps1-point-track-v1"
PEAK_SIGMA = 4.1
LINK_TOL = 2.1  # native PS1 pixels


def _sources(data, seeing):
    finite = np.isfinite(data)
    if not finite.any():
        return np.empty((0, 3))
    mid = np.median(data[finite])
    data = np.where(finite, data - mid, 0).astype(np.float32)
    weights = finite.astype(np.float32)
    background = uniform_filter(data, 31) / np.maximum(uniform_filter(weights, 31), 0.05)
    width = float(np.clip(seeing / 2.355, 1.0, 2.0))
    good = gaussian_filter(weights, width, mode="constant") > 0.90
    smoothed = gaussian_filter((data - background) * weights, width, mode="constant")
    sample = smoothed[good]
    if not len(sample):
        return np.empty((0, 3))
    loc = np.median(sample)
    noise = np.median(np.abs(sample - loc)) * 1.4826
    if not np.isfinite(noise) or noise <= 0:
        raise ValueError("No measurable background noise; retaining input for inspection")
    score = (smoothed - loc) / noise
    peak = good & finite & (score >= PEAK_SIGMA) & (score == maximum_filter(score, 5))
    ys, xs = np.nonzero(peak)
    points = []
    dy, dx = np.mgrid[-10:11, -10:11]
    annulus = (dx * dx + dy * dy >= 36) & (dx * dx + dy * dy <= 100)
    cy, cx = np.mgrid[-3:4, -3:4]
    template = np.exp(-(cx * cx + cy * cy) / (2 * width**2))
    template -= template.mean()
    for y, x in zip(ys, xs):
        # A compact centroid around the filtered peak, in top-left display coordinates.
        if x < 3 or y < 3 or x + 3 >= data.shape[1] or y + 3 >= data.shape[0]:
            continue
        yy, xx = y + dy, x + dx
        inside = annulus & (yy >= 0) & (xx >= 0) & (yy < data.shape[0]) & (xx < data.shape[1])
        yy, xx = yy[inside], xx[inside]
        ring = score[yy, xx][good[yy, xx]]
        if len(ring) < 35:
            continue
        floor = np.median(ring)
        snr = (score[y, x] - floor) / max(0.85, 1.4826 * np.median(abs(ring - floor)))
        core = data[y - 3 : y + 4, x - 3 : x + 4]
        core = core - core.mean()
        correlation = np.sum(core * template) / (
            np.linalg.norm(core) * np.linalg.norm(template) + 1e-9
        )
        if snr < PEAK_SIGMA or correlation < 0.48:
            continue
        patch = np.maximum(score[y - 2 : y + 3, x - 2 : x + 3] - score[y, x] * 0.45, 0)
        norm = patch.sum()
        offsets = np.arange(-2, 3)
        points.append(
            (
                x + np.dot(patch.sum(0), offsets) / norm,
                y + np.dot(patch.sum(1), offsets) / norm,
                snr,
            )
        )
    return np.asarray(points, dtype=float).reshape(-1, 3)


def _extract(group):
    native, common = [], []
    ref = None
    for frame in group["frames"]:
        path = store.directory(group["id"]) / (frame["id"] + ".fits")
        with fits.open(path, memmap=False) as hdus:
            hdu = hdus[0]
            data = np.flipud(np.asarray(hdu.data, dtype=np.float32))
            seeing = float(hdu.header.get("CHIP.SEEING", 3.5))
            transform = archive._wcs(hdu.header)
            points = _sources(data, seeing if math.isfinite(seeing) and seeing > 0 else 3.5)
        if ref is None:
            ref = transform
        aligned = np.empty((0, 2))
        if len(points):
            sky = transform.pixel_to_world(points[:, 0], frame["height"] - 1 - points[:, 1])
            x, y = ref.world_to_pixel(sky)
            aligned = np.column_stack((x, group["frames"][0]["height"] - 1 - y))
            if not np.isfinite(aligned).all():
                raise ValueError("Invalid celestial registration; retaining exposures")
        native.append(points)
        common.append(aligned)
    return native, common


def _remove_fixed(native, common, minutes):
    trees = [cKDTree(arr) for arr in common]
    filtered, aligned = [], []
    span = np.ptp(minutes)
    for i, xy in enumerate(common):
        epochs = np.tile(minutes[i], len(xy))
        earliest, latest = epochs.copy(), epochs.copy()
        count = np.ones(len(xy), dtype=int)
        for j, tree in enumerate(trees):
            if j == i or not len(xy):
                continue
            nearby = np.isfinite(tree.query(xy, distance_upper_bound=1.8)[0])
            count[nearby] += 1
            earliest[nearby] = np.minimum(earliest[nearby], minutes[j])
            latest[nearby] = np.maximum(latest[nearby], minutes[j])
        keep = ~((count >= 2) & (latest - earliest >= 0.45 * span))
        filtered.append(native[i][keep])
        aligned.append(xy[keep])
    return filtered, aligned


def _link(points, coords, times):
    trees = [cKDTree(x) for x in coords]
    matches = {}
    for i, j, k in itertools.combinations(range(len(times)), 3):
        if not all(len(coords[f]) for f in (i, j, k)):
            continue
        alpha = (times[j] - times[i]) / (times[k] - times[i])
        for a, start in enumerate(coords[i]):
            shift = coords[k] - start
            distances, middle = trees[j].query(start + alpha * shift, distance_upper_bound=LINK_TOL)
            for b in np.flatnonzero(np.isfinite(distances) & ((shift * shift).sum(1) >= 16)):
                triple = {i: a, j: int(middle[b]), k: int(b)}
                velocity = shift[b] / (times[k] - times[i])
                for f in range(len(times)):
                    if f not in triple and len(coords[f]):
                        delta, ix = trees[f].query(
                            start + (times[f] - times[i]) * velocity, distance_upper_bound=LINK_TOL
                        )
                        if np.isfinite(delta):
                            triple[f] = int(ix)
                ids = tuple(sorted(triple.items()))
                if ids in matches:
                    continue
                t = np.array([times[f] for f, _ in ids])
                pos = np.array([coords[f][p] for f, p in ids])
                dt = t - t.mean()
                v = dt @ pos / (dt @ dt)
                residual = np.linalg.norm(pos - pos.mean(0) - dt[:, None] * v, axis=1)
                snr = [points[f][p, 2] for f, p in ids]
                if residual.max() <= 1.6 and np.median(snr) >= 5.5:
                    matches[ids] = float(np.sqrt((residual * residual).mean()))
                if len(matches) > 8192:
                    raise ValueError("Ambiguous field: too many possible tracks. Inputs retained.")
    # A shorter track fully included in a longer track is the same proposal.
    unique, subsets = [], set()
    for ids in sorted(matches, key=lambda item: (-len(item), matches[item], item)):
        if ids in subsets:
            continue
        unique.append((ids, matches[ids]))
        for n in range(3, len(ids)):
            subsets.update(itertools.combinations(ids, n))
    return unique


def detect(group):
    frames = group["frames"]
    times = (np.array([f["jd_utc"] for f in frames]) - frames[0]["jd_utc"]) * 1440
    if len(times) < 3 or not np.isfinite(times).all() or np.any(np.diff(times) <= 0):
        raise ValueError("Three chronological independent epochs required")
    native, common = _extract(group)
    raw_counts = list(map(len, native))
    points, aligned = _remove_fixed(native, common, times)
    tracks = []
    for ids, rms in _link(points, aligned, times):
        obs = [
            {
                "frame_id": frames[f]["id"],
                "x": round(float(points[f][p, 0]), 3),
                "y": round(float(points[f][p, 1]), 3),
                "snr": round(float(points[f][p, 2]), 2),
            }
            for f, p in ids
        ]
        tracks.append(
            {"id": f"T{len(tracks) + 1:03d}", "observations": obs, "rms_px": round(rms, 3)}
        )
    return {
        "id": uuid.uuid4().hex,
        "version": VERSION,
        "at": store.now(),
        "sources": raw_counts,
        "after_static_veto": list(map(len, points)),
        "tracks": tracks,
    }


def prepare(gid):
    """Persist a completed screening before submitting any crops or removing any images."""
    with store.hold_images(gid):
        g = store.group(gid)
        if g.get("screening") or g.get("reviewed"):
            return g
        started = time.perf_counter()
        result = detect(g)
        result["elapsed_seconds"] = round(time.perf_counter() - started, 4)
        with store.lock():
            g = store.group(gid)
            if not g.get("reviewed"):
                g["screening"] = result
                store.save_group(g)
        return g
