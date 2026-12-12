"""Read and cache the MPC discovery attribution for a confirmed permanent number."""

from datetime import date, datetime, timezone
from html.parser import HTMLParser
import json
import re
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import uuid

import store


LISTS = "https://minorplanetcenter.net/iau/lists/"
OBSERVATIONS = "https://data.minorplanetcenter.net/api/get-obs"
PACKED_DIGITS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
_volumes = {}
_last_request = 0.


def _number(value):
    if not re.fullmatch(r"[1-9][0-9]{0,7}",str(value)):
        raise ValueError("MPC 查询需要确定的永久编号")
    return str(value)


def number_for(item):
    """Look only at a confirmed match or the explicit reference-object selector."""
    if item.get("status")!="known_match":
        return None
    evidence = item.get("evidence")
    checks = [item, item.get("verification"), item.get("deep_verification"),
              evidence.get("verification") if isinstance(evidence,dict) else None]
    numbers = set()
    for check in checks:
        if not isinstance(check,dict) or check.get("status","known_match")!="known_match":
            continue
        label = str(check.get("matched_object") or "").strip()
        m = re.fullmatch(r"(?:\(([1-9][0-9]{0,7})\)(?:\s+[^()|;]+)?|([1-9][0-9]{0,7}))",label)
        if m:
            numbers.add(m[1] or m[2])
    if item.get("is_control") and item.get("linkage_id")=="control-shindo":
        desigs = item.get("control_provenance",{}).get("request",{}).get("desigs")
        if desigs==["21390"]:
            numbers.add("21390")
    return numbers.pop() if len(numbers)==1 else None


class _Preformatted(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.inside = False
        self.content = []

    def handle_starttag(self,tag,attrs):
        if tag=="pre":
            self.inside = True
        elif tag=="br" and self.inside:
            self.content.append("\n")

    def handle_endtag(self,tag):
        if tag=="pre":
            self.inside = False
            self.content.append("\n")

    def handle_data(self,data):
        if self.inside:
            self.content.append(data)


def _discovery(html, number):
    parser = _Preformatted()
    parser.feed(html)
    lines = "".join(parser.content).splitlines()
    head = next((i for i,line in enumerate(lines) if "Discoverer(s)" in line and "Discovery" in line),None)
    if head is None or head+1>=len(lines):
        raise ValueError("MPC 发现表列头无法识别")
    h = lines[head]
    prov, dt, site = h.index("Prov."),h.index("Discovery"),lines[head+1].index("Site")
    name_ref, authors = h.rindex("Name"),h.index("Discoverer(s)")
    if not 0<prov<dt<site<name_ref<authors:
        raise ValueError("MPC 发现表列顺序变化")
    ids = [i for i,s in enumerate(lines) if re.match(r"^\s*\("+number+r"\)(?:\s|$)",s)]
    if not ids:
        return None
    if len(ids)!=1:
        raise ValueError("MPC 表中有多个相同永久编号")
    row = lines[ids[0]]
    raw_date = row[dt:site].strip()
    parsed = re.fullmatch(r"(\d{4})\s+(\d{2})\s+(\d{2})(\*)?",raw_date)
    if not parsed:
        raise ValueError("MPC 发现日期格式或注释无法识别："+raw_date)
    y,m,d = map(int,parsed.group(1,2,3))
    who = row[authors:].strip()
    for extra in lines[ids[0]+1:]:
        if not extra.strip() or extra[:authors].strip():
            break
        who += " " + extra.strip()
    if not who or who in {"-","?","Unknown"}:
        return None
    result = {"designation":row[:prov].strip(),"primary_provisional":row[prov:dt].strip(),
            "discovery_date":date(y,m,d).isoformat(),"location":row[site:name_ref].strip(),
            "name":who,"official_row":row}
    if parsed[4]:
        note=re.search(r"asterisk\s+after\s+the\s+discovery\s+date(.{0,500})",html,re.I|re.S)
        if not note or not re.search(r'href\s*=\s*["\'][^"\']*/mpec/K10/K10U20\.html["\']',note[1],re.I):
            raise ValueError("MPC 名录的发现日期带星号，但未找到可核实的 MPEC 2010-U20 脚注")
        result.update(discovery_date_marker="*", discovery_rule="MPEC 2010-U20",
                      discovery_rule_url="https://minorplanetcenter.net/mpec/K10/K10U20.html")
    return result


def _read(url, body=None, limit=3_000_000):
    global _last_request
    delay=.4-(time.monotonic()-_last_request)
    if delay>0:
        time.sleep(delay)
    _last_request=time.monotonic()
    headers={"User-Agent":"PS1-Asteroid-Workbench/2"}
    if body:
        headers["Content-Type"]="application/json"
    req=Request(url,method="GET",headers=headers,data=json.dumps(body).encode() if body else None)
    with urlopen(req,timeout=20) as response:
        data=response.read(limit+1)
        if len(data)>limit:
            raise ValueError("MPC 响应超过单目标读取上限")
        encoding=response.headers.get_content_charset() or "utf-8"
        return data.decode(encoding)


def _volume(url):
    # Repeated lookups in one process reuse the 5,000-object MPC table for one hour.
    entry=_volumes.get(url)
    if entry and time.monotonic()-entry[0]<3600:
        return entry[1]
    html=_read(url)
    if len(_volumes)>=64:
        del _volumes[min(_volumes,key=lambda k:_volumes[k][0])]
    _volumes[url]=(time.monotonic(),html)
    return html


def _discovery_station(number, when):
    value=int(number)
    if value<100000:
        packed=f"{value:05d}"
    elif value<620000:
        packed=PACKED_DIGITS[value//10000]+f"{value%10000:04d}"
    else:
        rest=value-620000
        digits=""
        for _ in range(4):
            rest,i=divmod(rest,62)
            digits=PACKED_DIGITS[i]+digits
        if rest:
            return None,None
        packed="~"+digits
    body={"desigs":[number],"output_format":["OBS80"]}
    raw=json.loads(_read(OBSERVATIONS,body,limit=8_000_000))[0]["OBS80"]
    rows=[s for s in raw.splitlines() if len(s)==80 and s[:5]==packed and s[12]=="*" and
          s[15:25]==when.replace("-"," ") and re.fullmatch(r"[A-Za-z0-9]{3}",s[77:80])]
    codes={s[77:80] for s in rows}
    return (rows[0][77:80],rows[0]) if len(codes)==1 else (None,None)


def cached(number):
    if number is None:
        return None
    path=store.DATA/"credit-sources"/(_number(number)+".json")
    return store.read_json(path) if path.is_file() else None


def lookup(number, *, refresh=False, renew_volume=False):
    number=_number(number)
    base=store.DATA/"credit-sources"
    prior=cached(number)
    if prior and prior["status"]=="found" and not refresh:
        return prior
    # Serialize the same identity across viewer and CLI without holding every
    # unrelated object behind a multi-minute batch of network round trips.
    with store.lock(f"credit-mpc-{int(number)%32:02d}",timeout=90):
        prior=cached(number)
        if prior and prior["status"]=="found" and not refresh:
            return prior
        start=5000*((int(number)-1)//5000)+1
        url=f"{LISTS}NumberedMPs{start:06d}.html"
        if renew_volume:
            _volumes.pop(url,None)
        receipt={"number":number,"source_url":url,"publication_date":None,"records":{"events":[]}}
        try:
            found=_discovery(_volume(url),number)
            if found:
                receipt.update(found,status="found",obs_code=None)
                try:
                    station,raw=_discovery_station(number,found["discovery_date"])
                    receipt.update(obs_code=station,station_observation=raw)
                except (OSError,IndexError,ValueError,KeyError) as exc:
                    receipt["station_error"]=str(exc)
                ref=(f"MPC Discovery Circumstances, {found['designation']} ({found['primary_provisional']}), "
                     f"{found['location']}. {url}")
                if found.get("discovery_rule"):
                    ref+=f" · 名录日期后的星号表示本行发现归属适用 {found['discovery_rule']}，规则见 {found['discovery_rule_url']}"
                event={"kind":"discovery_credit","name":found["name"],"party":"external",
                       "date":found["discovery_date"],"date_basis":"discovery_observation",
                       "discovery_date":found["discovery_date"],"publication_date":None,
                       "reference":ref,"designation":found["designation"]}
                if receipt["obs_code"]:
                    event["obs_code"]=receipt["obs_code"]
                    event["reference"]+=f" · 台站依据 MPC OBS80 {OBSERVATIONS} (permanent number {number})"
                receipt["records"]={"events":[event]}
            else:
                receipt["status"]="unknown"
        except HTTPError as exc:
            receipt.update(status="unknown" if exc.code==404 else "query_error",error=str(exc))
        except (OSError,ValueError) as exc:
            receipt.update(status="query_error",error=str(exc))
        receipt["checked_at"]=datetime.now(timezone.utc).isoformat(timespec="seconds")
        if receipt["status"]=="found":
            receipt["records"]["events"][0]["checked_at"]=receipt["checked_at"]
        if receipt["status"]!="found" and prior:
            last=prior if prior["status"]=="found" else prior.get("last_success")
            if last:
                receipt["last_success"]=last
        store.atomic_json(base/(number+".json"),receipt)
        store.atomic_json(base/".revision",uuid.uuid4().hex)
        return receipt


def merge(records,receipt):
    """Attach external MPC information as a derived fact, leaving manual records intact."""
    if not receipt:
        return records or {}
    success=receipt if receipt.get("status")=="found" else receipt.get("last_success")
    if not success:
        return records or {}
    old=records or {}
    events=list(old.get("events",[]))
    for event in success["records"]["events"]:
        if event not in events:
            events.append(event)
    return dict(old,events=events)
