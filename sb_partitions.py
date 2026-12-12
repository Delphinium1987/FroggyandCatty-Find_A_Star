"""Resume an SB-Ident catalog query after a historical full-catalog timeout."""

from datetime import datetime, timedelta, timezone
from threading import Lock

import store


REQUESTS_PER_PASS = 3
TIMEOUT = 45
_service = Lock()


def full_query(query, obs, width, magnitude, timeout):
    with _service:
        return query(obs,width,magnitude,timeout)


def _cuts(lo, hi):
    if lo is None and hi is None:
        return ["om|ND"]
    return ([f"om|GE|{lo:g}"] if lo is not None else []) + ([f"om|LT|{hi:g}"] if hi is not None else [])


def _recent_state(path):
    state = store.read_json(path) if path.is_file() else None
    if state and datetime.now(timezone.utc)-datetime.fromisoformat(state["started"]) < timedelta(days=7):
        return state
    return None


def snapshot(path):
    state = _recent_state(path)
    return _result(path, state) if state else None


def resume(path, query, obs, width, magnitude, previous=None):
    """Cover every ascending-node longitude, both open ends and the NULL population.

    A partial union can suggest a positive Horizons target, but cannot clear a field.
    Keep complete partitions for up to a week to avoid mixing old catalog vintages.
    """
    state = _recent_state(path)
    if not state:
        full = previous
        if not full or full.get("status")!="timeout":
            full = full_query(query,obs,width,magnitude,60)
        if full["status"] != "timeout":
            return full
        bounds = [(None,None), *((lo or None,lo+10 if lo+10<360 else None) for lo in range(0,360,10))]
        state = {"started":store.now(), "full_query":full, "complete":[],
                 "pending":[{"lo":lo,"hi":hi} for lo,hi in bounds]}
        store.atomic_json(path,state)

    # Older receipts can contain much wider pending ranges. Refine only the remaining coverage.
    pending = []
    for part in state["pending"]:
        lo,hi = part["lo"],part["hi"]
        if (lo,hi)!=(None,None) and (hi or 360)-(lo or 0)>15:
            marks = [lo,*range(int(lo or 0)+10,int(hi or 360),10),hi]
            pending.extend(dict(lo=a,hi=b) for a,b in zip(marks,marks[1:]))
        else:
            pending.append(part)
    state["pending"] = pending
    for _ in range(REQUESTS_PER_PASS):
        if not state["pending"]:
            break
        part = state["pending"].pop(0)
        lo,hi = part["lo"],part["hi"]
        with _service:
            answer = query(obs,width,magnitude,TIMEOUT,constraints=_cuts(lo,hi))
        if answer["status"] == "ok":
            state["complete"].append({"lo":lo,"hi":hi,"result":answer,"checked_at":store.now()})
        else:
            part["last_error"] = answer.get("error",answer["status"])
            part["last_status"] = answer["status"]
            start = 0 if lo is None else lo
            end = 360 if hi is None else hi
            if answer["status"] == "timeout" and (lo,hi)!=(None,None) and end-start>7:
                mid = (start+end)/2
                state["pending"].extend([{"lo":lo,"hi":mid},{"lo":mid,"hi":hi}])
            else:
                state["pending"].append(part)
        store.atomic_json(path,state)
        if answer["status"] not in ("ok","timeout"):
            break
    return _result(path, state)


def _result(path, state):
    objects = {}
    for part in state["complete"]:
        for obj in part["result"]["objects"]:
            if obj["key"] not in objects or obj["separation_arcsec"] < objects[obj["key"]]["separation_arcsec"]:
                objects[obj["key"]] = obj
    remaining = state["pending"]
    result = dict(state["full_query"],status="partial" if remaining else "ok",full_query_status=state["full_query"]["status"],
                  objects=sorted(objects.values(),key=lambda o:o["separation_arcsec"]),
                  total_in_fov=len(objects),partitioned=True,partition_started=state["started"],
                  completed_partitions=len(state["complete"]),remaining_partitions=len(remaining),
                  partition_receipt=path.name)
    if remaining:
        result["error"] = f"历史星历分区已完成 {len(state['complete'])}，待查 {len(remaining)}"
        result["last_partition_error"] = next((p["last_error"] for p in reversed(remaining) if p.get("last_error")),None)
        result["partition_errors"] = any(p.get("last_status", "timeout" if
            "超时" in p.get("last_error","") else "error") != "timeout" for p in remaining if p.get("last_error"))
    else:
        result.pop("error",None)
        result.pop("http_status",None)
        result["pass"] = "second_pass_partition_union"
    return result
