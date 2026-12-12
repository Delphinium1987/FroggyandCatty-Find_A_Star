"""Seekable access to immutable PS1 compressed masks, shared by concurrent cutout readers."""

import io
import os
import re
from collections import OrderedDict
from concurrent.futures import Future
from threading import Lock
from urllib.request import Request, urlopen

import transfers


BLOCK = 64 * 1024
MAX_FILE = 16 * 1024 * 1024
CACHE_BYTES = 64 * 1024 * 1024
_blocks = OrderedDict()
_loading = {}
_bytes = 0
_lock = Lock()


class ChangedMask(OSError):
    pass


def invalidate(url):
    global _bytes
    with _lock:
        for key in [key for key in _blocks if key[0]==url]:
            _bytes -= len(_blocks.pop(key)[3])


def _fetch(url, start, tag):
    headers = {"Range": f"bytes={start}-{start+BLOCK-1}", "Accept-Encoding": "identity",
               "User-Agent": "PS1-Asteroid-Workbench/2"}
    if tag:
        headers["If-Range"] = tag
    with transfers.http_slot("warp.mask") as receipt, urlopen(Request(url, headers=headers), timeout=40) as response:
        version = response.headers.get("ETag") or response.headers.get("Last-Modified", "")
        if tag and version and tag != version:
            raise ChangedMask("PS1 mask changed during the range read")
        if response.status == 206:
            match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
            if not match:
                raise OSError("Missing PS1 mask Content-Range")
            first, last, size = map(int, match.groups())
            if not (0 < size <= MAX_FILE and first == start and last == min(start+BLOCK, size)-1):
                raise OSError("Unexpected PS1 mask byte range")
            raw = response.read(last-first+2)
            if len(raw) != last-first+1:
                raise OSError("Incomplete PS1 mask byte range")
        elif response.status == 200:
            raw = response.read(MAX_FILE+1)
            first, size = 0, len(raw)
            if not 0 < size <= MAX_FILE:
                raise OSError("Invalid native PS1 mask size")
        else:
            raise OSError(f"PS1 mask HTTP {response.status}")
        if receipt is not None:
            receipt["bytes"] = len(raw)
    return first, size, version, raw


def _block(url, start, tag):
    global _bytes
    key = (url, start, tag)
    with _lock:
        if key in _blocks:
            _blocks.move_to_end(key)
            return _blocks[key]
        pending = _loading.get(key)
        owner = pending is None
        if owner:
            pending = _loading[key] = Future()
    if not owner:
        return pending.result()
    try:
        result = _fetch(url, start, tag)
        with _lock:
            _blocks[key] = result
            _bytes += len(result[3])
            while _bytes > CACHE_BYTES and _blocks:
                _bytes -= len(_blocks.popitem(last=False)[1][3])
        pending.set_result(result)
        return result
    except BaseException as exc:
        pending.set_exception(exc)
        raise
    finally:
        with _lock:
            del _loading[key]


class MaskReader(io.RawIOBase):
    """Astropy reads the FITS table descriptors and the compressed tiles it actually uses."""

    def __init__(self, url):
        super().__init__()
        self.url = url
        self.position = 0
        self.first = _block(url, 0, "")
        self.size, self.tag = self.first[1:3]

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.position

    def seek(self, offset, whence=os.SEEK_SET):
        if whence not in (os.SEEK_SET, os.SEEK_CUR, os.SEEK_END):
            raise ValueError("Invalid seek origin")
        base = (0, self.position, self.size)[whence]
        if base+offset < 0:
            raise ValueError("Invalid mask offset")
        self.position = base+offset
        return self.position

    def read(self, size=-1):
        end = self.size if size is None or size < 0 else min(self.size, self.position+size)
        pieces = []
        while self.position < end:
            pos = self.position
            block = self.first if pos < len(self.first[3]) else _block(self.url, pos//BLOCK*BLOCK, self.tag)
            start, total, _, data = block
            if total != self.size or not start <= pos < start+len(data):
                raise ChangedMask("PS1 mask changed during the range read")
            if start == 0 and len(data) == total:
                self.first = block
            chunk = data[pos-start:min(end-start,len(data))]
            pieces.append(chunk)
            self.position += len(chunk)
        return b"".join(pieces)
