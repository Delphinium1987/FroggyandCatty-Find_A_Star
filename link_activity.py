"""Bounded local activity feed shared by CLI workers and the cross-night viewer."""

from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import os
import re
from uuid import uuid4

import store


CATEGORIES = ("catalog", "link-run", "review-linkages")
TAIL_BYTES = 64 * 1024


def directory():
    return store.DATA / "link-jobs"


def begin(category, token=None):
    token = token or os.environ.get("PANSTARRS_LOG_TASK") or uuid4().hex
    if category not in CATEGORIES or not re.fullmatch("[0-9a-f]{32}",token):
        raise ValueError("无效的日志任务")
    store.atomic_json(directory()/(category+".current.json"),{"token":token})
    return token


def _current(category):
    pointer = directory()/(category+".current.json")
    if pointer.is_file() and not pointer.is_symlink():
        token = store.read_json(pointer).get("token")
        if isinstance(token,str) and re.fullmatch("[0-9a-f]{32}",token):
            return token
    return None


def event(category, message, level="info", *, task=None):
    stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    line = " ".join(str(message).splitlines())
    folder = directory()
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / (category + ".events")).open("ab") as stream:
        stream.write(f"{stamp}\t{level}\t{line[:1000]}\n".encode("utf-8"))
    if task:
        with (folder / f"{category}-{task}.events").open("ab") as stream:
            stream.write(f"{stamp}\t{level}\t{line}\n".encode("utf-8"))


def _tail(path, limit):
    if path.is_symlink() or not path.is_file():
        return [], ""
    with path.open("rb") as stream:
        size = stream.seek(0, 2)
        stream.seek(max(0, size - TAIL_BYTES))
        lines = stream.read(TAIL_BYTES).decode("utf-8", errors="replace").splitlines()
    if size > TAIL_BYTES:
        lines = lines[1:]
    stamp = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(timespec="milliseconds")
    return lines[-limit:], stamp


def tail_logs(category="all", tail=80):
    if category not in ("all", *CATEGORIES) or type(tail) is not int or not 1 <= tail <= 200:
        raise ValueError("日志类别或条数无效（1–200）")
    entries = []
    for cat in CATEGORIES if category == "all" else (category,):
        task = _current(cat)
        for suffix in (".log", ".events"):
            stem = f"{cat}-{task}" if task and suffix==".log" else cat
            lines, modified = _tail(directory() / (stem + suffix), tail)
            for line in lines:
                if not line.strip():
                    continue
                if suffix == ".events":
                    fields = line.split("\t", 2)
                    if len(fields) != 3:
                        continue
                    ts, level, message = fields
                else:
                    ts, level, message = modified, "log", line
                entries.append(dict(ts=ts, category=cat, level=level, message=message))
    entries.sort(key=lambda e: e["ts"])
    return {"entries": entries[-tail:]}


def _legacy_start(stream, size, category):
    marker = {"catalog":" 开始摄取","link-run":" · 准备星表快筛与窗口",
              "review-linkages":" · 开始复核 · "}[category].encode()
    queued = " 已加入任务队列".encode()
    start = pending = None
    while (offset := stream.tell()) < size:
        row = stream.readline(min(65536,size-offset))
        if not row:
            break
        message = row.rstrip().split(b"\t",2)[-1]
        if message.endswith(queued):
            start = pending = offset
        elif marker in message:
            start = pending if pending is not None else offset
            pending = None
        else:
            pending = None
    return start


@contextmanager
def full_logs(category):
    """Hold the opened files and their sizes so an active task can keep appending."""
    if category not in ("all", *CATEGORIES):
        raise ValueError("无效的日志类别")
    folder = directory()
    if folder.resolve() != store.DATA.resolve()/folder.name or folder.is_symlink():
        raise FileNotFoundError("日志目录不可用")
    with ExitStack() as handles:
        parts = []
        for cat in CATEGORIES if category == "all" else (category,):
            token = _current(cat)
            stem = f"{cat}-{token}" if token else cat
            for suffix in (".events",".log"):
                path = folder/(stem+suffix)
                if path.is_symlink() or not path.is_file() or path.resolve().parent != folder.resolve():
                    continue
                stream = handles.enter_context(path.open("rb"))
                size = os.fstat(stream.fileno()).st_size
                if not token and suffix==".events":
                    start = _legacy_start(stream,size,cat)
                    if start is None:
                        continue
                    stream.seek(start)
                    size -= start
                parts.append((f"\n--- {path.name} ---\n".encode("ascii"),stream,size))
        if not parts:
            raise FileNotFoundError("当前任务尚无可下载的日志")
        yield parts
