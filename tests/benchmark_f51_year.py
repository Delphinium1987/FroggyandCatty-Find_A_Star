"""Run the cached F51 ITF year through the regular linker in an isolated, temporary ledger."""

import argparse
import json
from contextlib import closing
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import catalog_sources
import known_filter
import link_db
import link_pipeline
import store


def benchmark(year,workers):
    root = store.DATA
    archive = root/"catalogs/itf/itf.txt.gz"
    catalog = known_filter.cache_path()
    start,end = f"{year}-01-01",f"{year}-12-31"
    with TemporaryDirectory(prefix="ps1-f51-year-") as tmp, patch.object(store,"DATA",Path(tmp)), \
            patch.object(known_filter,"cache_path",return_value=catalog):
        t0=monotonic()
        with closing(link_db.connect()) as db:
            ingested = catalog_sources.ingest_itf(db,archive,{"F51"},start,end)
        t1=monotonic()
        print(f"F51 {year}: {ingested['added']} observations loaded in {t1-t0:.1f}s",flush=True)
        result = link_pipeline.run("f51-year",start,end,"main-belt",workers,min_nights=3)
        elapsed=monotonic()-t1
        with closing(link_db.connect()) as db:
            windows=[dict(r) for r in db.execute("SELECT first,last,done,elapsed_s FROM link_windows ORDER BY first")]
            tracklets=db.execute("SELECT count(*) FROM run_tracklets").fetchone()[0]
            nights=dict(db.execute("SELECT n_nights,count(*) FROM linkages GROUP BY n_nights"))
            qualified=[]
            for row in db.execute("SELECT linkage_id,n_nights,n_obs,arc_days,orbit_result FROM linkages WHERE n_nights>=3 ORDER BY linkage_id"):
                fit=dict(row)
                fit.update(json.loads(fit.pop("orbit_result")))
                qualified.append(fit)
            selection=db.execute("SELECT selection FROM link_runs WHERE name='f51-year'").fetchone()[0]
    report=dict(year=year,station="F51",source=str(archive),source_bytes=archive.stat().st_size,workers=workers,
                scope="ITF catalog, main belt, within-year recovery, no image/model/online verification",
                ingest_seconds=round(t1-t0,2),link_seconds=round(elapsed,2),ingestion=ingested,selection=json.loads(selection),
                tracklets=tracklets,nights=nights,qualified=qualified,windows=windows,**result)
    dest=root/"validation"/f"f51-{year}-optimized"/"result.json"
    store.atomic_json(dest,report)
    print(json.dumps({k:report[k] for k in ("year","ingest_seconds","link_seconds","tracklets","linkages","held","nights")}),flush=True)
    return report


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--year",type=int,default=2014)
    parser.add_argument("--workers",type=int,default=4)
    args=parser.parse_args()
    benchmark(args.year,args.workers)
