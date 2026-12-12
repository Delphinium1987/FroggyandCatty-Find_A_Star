"""Local human-review packages with archival astrometry and referenced pixel evidence."""

from contextlib import closing
from datetime import date, timedelta
import hashlib
import json
import math
from pathlib import Path
import re
import tempfile
from zipfile import ZipFile, ZIP_STORED

from archive import Time
import link_db
import store
import verification


# MPC1992 column 72 -> ADES catalog names (MPC Valid ADES Field Values).
CATALOG = dict(zip("abcdefghijklmnopqrstuvwxyz", (
    "USNOA1 USNOSA1 USNOA2 USNOSA2 UCAC1 Tyc1 Tyc2 GSC1.0 GSC1.1 GSC1.2 GSC2.2 "
    "ACT GSCACT SDSS8 USNOB1 PPM UCAC4 UCAC2 USNOB2 PPMXL UCAC3 NOMAD CMC14 Hip2 Hip1 GSC"
).split()))
CATALOG.update(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", (
    "AC SAO1984 SAO AGK3 FK4 ACRS LickGas Ida93 Perth70 COSMOS Yale 2MASS GSC2.3 SDSS7 "
    "SSTRC1 MPOSC3 CMC15 SSTRC4 URAT1 URAT2 Gaia1 Gaia2 Gaia3 Gaia3E UCAC5 ATLAS2"
).split()))
CATALOG.update(zip("0123456789@!^$*&", (
    "IHW PS1_DR1 PS1_DR2 Gaia_Int GZ UBAD Gaia_2016 ZZCAT APASS UBSC AG AKARI IRASPSC LSST2502 SDSS16 SDSS9"
).split()))
MODES = {" ":"PHO","P":"PHO","B":"CMO","C":"CCD","c":"CCD","T":"MER","M":"MIC","e":"ENC","n":"VID"}


def _utc(jd):
    return Time(jd, format="jd", scale="utc", precision=3)


def _obs80(e, label):
    # Integer rounding before divmod carries across minute/hour/day boundaries.
    mjd_ticks = round((e["jd_utc"]-2400000.5)*1_000_000)
    mjd_day, fraction = divmod(mjd_ticks,1_000_000)
    day = date(1858,11,17) + timedelta(days=mjd_day)
    stamp = day.strftime("%Y %m %d.")+f"{fraction:06}"
    ticks = round(e["ra_deg"]*24000) % 8640000
    hour, remainder = divmod(ticks,360000)
    minute, ss = divmod(remainder,6000)
    ra = f"{hour:02} {minute:02} {ss/100:05.2f}"
    degrees, remainder = divmod(round(abs(e["dec_deg"])*36000),36000)
    minute, ss = divmod(remainder,600)
    sign = "-" if math.copysign(1,e["dec_deg"])<0 else "+"
    dec = f"{sign}{degrees:02} {minute:02} {ss/10:04.1f}"
    band = e.get("band") or " "
    if len(band)!=1:
        raise ValueError(f"Unsupported MPC1992 band {band!r}")
    mag = f"{e['mag']:5.1f}" if e.get("mag") is not None else " "*5
    line = f"     {label:7}  C{stamp:17}{ra:12}{dec:12}{' '*9}{mag}{band}{' '*6}{e['obs_code']}"
    if len(line)!=80 or not line.isascii():
        raise ValueError("Cannot encode 80-column optical measurement")
    return line


def _observation_files(epochs, gid, formats):
    label = "L"+hashlib.sha256(gid.encode()).hexdigest()[:6]
    measured = sorted((e for e in epochs if e.get("det_id") and not e.get("is_missing_pred")),
                      key=lambda e:e["jd_utc"])
    if not measured or len({r["night"] for r in measured})<2:
        raise ValueError("Export needs measured observations on multiple nights")
    lines, original = [], []
    psv = ["# version=2022", "trkSub|mode|stn|obsTime|ra|dec|astCat|mag|band|photCat"]
    for e in measured:
        if (not re.fullmatch(r"[A-Za-z0-9]{3}",e["obs_code"]) or not 0<=e["ra_deg"]<360
                or not -90<=e["dec_deg"]<=90):
            raise ValueError("Invalid station or coordinates in linkage")
        flags = e.get("flags_json") or {}
        flags = json.loads(flags) if isinstance(flags,str) else flags
        raw = flags.get("mpc80")
        if raw:
            if len(raw)!=80 or not raw.isascii() or raw[77:80]!=e["obs_code"]:
                raise ValueError("Inconsistent original ITF observation")
            original.append(raw)
            lines.append("     "+label+" "+raw[13:])
            mode = MODES.get(raw[14],"UNK")
            cat = CATALOG.get(raw[71],"UNK")
        else:
            if e["source"]!="ps1":
                raise ValueError(f"Missing MPC1992 provenance for {e['det_id']}")
            lines.append(_obs80(e,label))
            mode,cat = "CCD","UNK"
        mag = "" if e.get("mag") is None else f"{e['mag']:.3f}"
        band = (e.get("band") or "UNK") if mag else ""
        if mag and (e["source"]=="ps1" or e["obs_code"] in {"F51","F52"}) and band in {"g","r","i","z","y","w"}:
            band = "P"+band
        psv.append("|".join([label,mode,e["obs_code"],_utc(e["jd_utc"]).isot+"Z",
                             f"{e['ra_deg']:.8f}",f"{e['dec_deg']:.8f}",cat,mag,band,
                             "UNK" if mag else ""]))
    files = {}
    for key, name, data in (("ades","observations.psv",psv),("mpc80","observations.mpc80",lines)):
        if key in formats:
            files[name] = ("\n".join(data)+"\n").encode("ascii")
    if original:
        files["original-itf.mpc80"] = ("\n".join(original)+"\n").encode("ascii")
    return files, label


def _md(value):
    if isinstance(value,(list,dict)):
        value=json.dumps(value,ensure_ascii=False)
    text="" if value is None else str(value)
    return (text.replace("\n"," ").replace("\r"," ").replace("\\","\\\\").replace("|","\\|")
                .replace("[","\\[").replace("]","\\]").replace("<","&lt;").replace(">","&gt;"))


def _credit_documents(link, exported):
    assessment=link["credit"]
    measured=[
        {"id":e["det_id"],"source":e["source"],"obs_code":e["obs_code"],
         "exposure_midpoint_utc":_utc(e["jd_utc"]).isot+"Z"}
        for e in link["epochs"] if e.get("det_id") and not e.get("is_missing_pred")
    ]
    record={"linkage_id":link["linkage_id"],"status":link["status"],"exported_at_utc":exported,
            "observation_epochs":measured,"credit":assessment}
    states={"supported":"有依据","pending":"待补证","not_applicable":"不适用","confirmed":"已有确认"}
    parties={"team":"本团队","external":"外部参与方","unknown":"归属待核"}
    events={"submitted":"发送记录","received":"收到回执","accepted":"收录","designation":"获得编号",
            "discovery_credit":"发现归属","linkage_credit":"链接归属","measurement_credit":"测量归属",
            "correction_credit":"更正测量归属","new_designation":"MPC 新分配编号","published":"观测发表","archived":"观测归档"}
    sections=["## 署名审核", "",f"终审包生成时间（UTC） {_md(exported)}。", "",
              "| 角色 | 依据状态 | 名称及归属 | 理由与证据 |","|---|---|---|---|"]

    def row(label,v):
        who=" · ".join(_md(i) for i in (v.get("name"),parties.get(v.get("attribution"))) if i)
        why=" · ".join(_md(v[k]) for k in ("reason","evidence") if v.get(k))
        return f"| {label} | {_md(states.get(v.get('status'),v.get('status')))} | {who} | {why} |"

    def event_line(e):
        basis={"event":"事件日期","discovery_observation":"发现观测日期","reference_checked":"核查日期"}
        fields=(events.get(e["kind"],e["kind"]),e.get("name"),parties.get(e.get("party")),
                basis.get(e.get("date_basis"),"事件日期")+" "+e["date"],
                "公布日期 "+(e.get("publication_date") or "未载明") if e.get("date_basis")=="discovery_observation" else None,
                e.get("checked_at"),e.get("designation"),e.get("obs_code"),e.get("epochs"),e.get("reference"))
        return "- "+" · ".join(_md(v) for v in fields if v)

    for key,label in (("discovery","发现署名"),("linkage","轨道链接"),("measurement","独立测量")):
        sections.append(row(label,assessment["roles"][key]))
    sections.append(row("实际提交者",assessment["submitter"]))
    sections.extend(["","### 官方归属依据",""])
    sections.extend(event_line(e) for e in assessment.get("official",[]))
    if not assessment.get("official"):
        sections.append("尚无官方归属记录。")
    sections.extend(["","### 贡献事件与时间",""])
    sections.extend(event_line(e) for e in assessment.get("events",[]))
    if not assessment.get("events"):
        sections.append("尚无另行登记的贡献事件。")
    sections.extend(["","### 独立历元证据","",
                     "| 实测标识 | 曝光中点 UTC | 台站及来源 | 测量署名依据 |","|---|---|---|---|"])
    credit_epochs={e["id"]:e for e in assessment.get("epochs",[])}
    for e in measured:
        provenance=credit_epochs.get(e["id"],{})
        measurement=provenance.get("measurement",{})
        parts=[measurement.get("name"),parties.get(measurement.get("attribution")),
               measurement.get("reason"),measurement.get("evidence")]
        facts=provenance.get("facts") or {}
        if facts.get("jd_utc") is not None:
            parts.append("独立天测采用的曝光中点 UTC "+_utc(facts["jd_utc"]).isot+"Z")
        if facts:
            parts.append(facts)
        details=" · ".join(_md(v) for v in parts if v)
        sections.append(f"| {_md(e['id'])} | {e['exposure_midpoint_utc']} | {_md(e['obs_code'])} / "
                        f"{_md(e['source'])} | {details} |")
    sections.extend(["","### 原观测与独立处理时间","",
                     "| 历元 | 原测量者 / 原提交者 | 原提交 / 归档 / 发表 | 独立复测 | 本次提交者 / 提交时间 | 收件回执 / 时间 |",
                     "|---|---|---|---|---|---|"])
    for e in measured:
        p=credit_epochs.get(e["id"],{})
        fields=(("original_measurer","original_submitter"),("original_submitted_at","archived_at","published_at"),
                ("measured_at",),("submitter","submitted_at"),("receipt","receipt_at"))
        cells=[" / ".join(_md(p.get(k) or "未载明") for k in labels) for labels in fields]
        sections.append("| "+" | ".join([_md(e["id"]),*cells])+" |")
    return record,"\n".join(sections)+"\n"


def require_exportable(link):
    from linkage_evidence import visual_confirmed
    evidence = link.get("evidence") or {}
    catalog_only = link["status"] == "confirmed_itf_unmatched"
    if not catalog_only:
        if link["status"] != "confirmed_unmatched" or not visual_confirmed(evidence):
            raise ValueError("只有通过逐夜查证的纯 ITF 或视觉确认轨链可导出终审包")
        measured = {e["det_id"]:e["night"] for e in link["epochs"] if e.get("det_id") and not e.get("is_missing_pred")}
        imaged = {e["night"] for e in evidence.get("epochs",[]) if e.get("status")=="ready"
                  and not e.get("is_missing_pred") and e.get("det_id") in measured and measured[e["det_id"]]==e["night"]
                  and e.get("fits",{}).get("warp") and e.get("images",{}).get("warp")}
        if len(imaged.intersection(evidence["sol"]["supported_nights"]))<2:
            raise ValueError("视觉终审包需要至少两个 Sol 支持夜晚的实测原图")
    if not verification.verified_unmatched(link["epochs"],evidence.get("verification"),itf_only=catalog_only):
        raise ValueError("导出需要覆盖全部实测的逐夜未匹配回执，纯 ITF 路径至少需要三晚")


def export(gid, formats="ades,mpc80"):
    gid = store.identifier(gid)
    formats = set(formats.split(",") if isinstance(formats,str) else formats)
    if not formats or not formats <= {"ades","mpc80"}:
        raise ValueError("Formats must be ades, mpc80, or both")
    folder = store.DATA/"deliverables"/gid
    result = folder/("-".join(sorted(formats))+".zip")
    with store.lock(), closing(link_db.connect()) as db:
        link = link_db.linkage(db,gid)
        require_exportable(link)
        evidence = link.get("evidence") or {}
        check = evidence.get("verification") or {}
        catalog_only = link["status"] == "confirmed_itf_unmatched"
        files, label = _observation_files(link["epochs"],gid,formats)
        credit_record,credit_report=_credit_documents(link,store.now())
        files["credit.json"]=json.dumps(credit_record,ensure_ascii=False,allow_nan=False,indent=2).encode("utf-8")
        files["linkage.json"] = json.dumps(link,ensure_ascii=False,allow_nan=False,indent=2).encode("utf-8")
        if catalog_only:
            available = len(evidence.get("image_summary",{}).get("ready_nights",[]))
            basis = f"纯 MPC ITF 天测链接。本次保留可用公开裁图 {available} 晚。终审依据为原台站上报的天测与逐夜多源查证。"
            observed = [e for e in evidence.get("epochs",[]) if e.get("det_id") and not e.get("is_missing_pred")]
            if observed and all(e.get("status")=="unsupported_archive" for e in observed):
                basis += " 全部实测曝光均无 PS1 DR2 公开裁图覆盖。"
            elif any(e.get("status")=="not_queried" for e in observed):
                basis += " 部分实测历元仅核查了星历，公开图像覆盖尚待核对。"
            if evidence.get("sol"):
                basis += " 已有图像判读为 "+_md(evidence["sol"].get("linkage_verdict"))+"，详见视觉回执。"
        else:
            basis = "视觉确认轨链。终审依据包括独立夜晚的原图、Sol 回执及逐夜多源查证。"
        for item in check.get("deferred_sources",[]):
            basis += f"\n\n{item['night']} {item['obs_code']} 的 SB-Ident 历史历元超时，"
            remaining = item.get("remaining_partitions")
            basis += f"尚余 {remaining} 个分区待补查。" if remaining is not None else "可选分区补查待完成。"
        files["report.md"] = (
            f"# {gid} 跨夜候选终审\n\n"
            f"本地轨链代号 {label}。共 {link['n_obs']} 次实测，跨 {link['n_nights']} 晚，"
            f"弧长 {link['arc_days']:.3f} 天。二体拟合 RMS 为 {link['rms']:.3f} 角秒。\n\n"
            f"{basis}\n\nobservations 文件供归档交换与本地定轨。提交者身份、设备和测量误差需由人工核实。"
            "ITF 测量已经上报 MPC。original-itf.mpc80（如有）保留原短轨迹号、观测台站及原始记录。"
            "linkage.json 保存输入标识、轨道、逐点残差、视觉回执及星历查证结果。"
            "回推位置仅用于找图。\n\n"+credit_report
        ).encode("utf-8")
        evidence_base = (store.DATA/"linkages"/gid).resolve()
        paths = {}
        for epoch in (link.get("evidence") or {}).get("epochs",[]):
            for kind in ("fits","images"):
                for rel in epoch.get(kind,{}).values():
                    path = (evidence_base/rel).resolve()
                    if not path.is_relative_to(evidence_base) or path.suffix not in {".fits",".png"}:
                        raise ValueError("Invalid evidence file reference")
                    if not path.is_file():
                        raise FileNotFoundError(f"Missing retained evidence: {path}")
                    paths["evidence/"+path.relative_to(evidence_base).as_posix()] = path
        # ZIP_STORED permits a conservative upper bound before writing, even for FITS noise.
        sizes = {k:len(v) for k,v in files.items()}
        sizes.update({k:v.stat().st_size for k,v in paths.items()})
        needed = 128+sum(n+256+2*len(k.encode("utf-8")) for k,n in sizes.items())
        store._ensure_capacity(store.inventory()[1],needed,(),None)
        folder.mkdir(parents=True,exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=folder,suffix=".zip",prefix=".stage-",delete=False) as tmp:
            scratch = Path(tmp.name)
        try:
            with ZipFile(scratch,"w",compression=ZIP_STORED) as package:
                for k,data in files.items():
                    package.writestr(k,data)
                for k,path in paths.items():
                    package.write(path,k)
            store._replace(scratch,result)
        finally:
            scratch.unlink(missing_ok=True)
    return {"path":str(result.resolve()),"linkage_id":gid,"formats":sorted(formats),"bytes":result.stat().st_size}
