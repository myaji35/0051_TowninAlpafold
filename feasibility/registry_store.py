"""Address index for registry PDFs placed by the server administrator."""

import os
import re
import stat
import subprocess
from contextlib import contextmanager
from threading import Lock

from .registry import extract_pdf_text, parse_registry_pdf

HEADING = re.compile(r"^[ \t]*\[\s*(?:건물|토지)\s*\][ \t]*(.+)$", re.MULTILINE)
DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


def _file_stamp(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _address_key(address):
    if not isinstance(address, str):
        return None
    compact = re.sub(r"\s+", "", address)
    compact = re.sub(r"^서울특별시", "서울", compact)
    return compact or None


@contextmanager
def _open_fd(path, flags, *, dir_fd=None):
    fd = os.open(path, flags, dir_fd=dir_fd)
    try:
        yield fd
    finally:
        os.close(fd)


class RegistryStore:
    def __init__(self, data_root, *, max_bytes):
        self.data_root = data_root
        self.max_bytes = max_bytes
        self._lock = Lock()
        self._index = {}

    def lookup(self, address):
        return max(self.lookup_documents(address).values(),
                   key=lambda record: record["viewed_at"] or "", default=None)

    def lookup_documents(self, address):
        key = _address_key(address)
        if key is None:
            return {}
        with self._lock:
            try:
                with _open_fd(self.data_root, DIRECTORY_FLAGS) as root:
                    with _open_fd("registry-store", DIRECTORY_FLAGS, dir_fd=root) as directory:
                        return self._lookup(directory, key)
            except OSError:
                self._index.clear()
                return {}

    def _lookup(self, directory, key):
        index = {}
        newest = {}
        for name in sorted(os.listdir(directory)):
            if not name.endswith(".pdf"):
                continue
            try:
                with _open_fd(name, FILE_FLAGS, dir_fd=directory) as fd:
                    info = os.fstat(fd)
                    if not stat.S_ISREG(info.st_mode) or info.st_size > self.max_bytes:
                        continue
                    stamp = _file_stamp(info)
                    cached_stamp, location = self._index.get(name, (None, None))
                    if stamp == cached_stamp and location != key:
                        index[name] = (stamp, location)
                        continue
                    with os.fdopen(os.dup(fd), "rb") as stream:
                        body = stream.read(self.max_bytes + 1)
                    if (stamp != _file_stamp(os.fstat(fd)) or len(body) > self.max_bytes
                            or not body.startswith(b"%PDF-")):
                        continue
                    if stamp != cached_stamp:
                        page = extract_pdf_text(body, first_page=True).split("\f", 1)[0]
                        header = HEADING.search(page)
                        location = _address_key(header[1]) if header else None
                    index[name] = (stamp, location)
                    if location == key:
                        evidence = parse_registry_pdf(body, server_stored=True)
                        kind = evidence.get("kind")
                        if evidence["status"] == "ok" and (
                            kind not in newest or (evidence["viewed_at"] or "") > (newest[kind]["viewed_at"] or "")
                        ):
                            newest[kind] = evidence
            except (OSError, subprocess.SubprocessError, UnicodeError, ValueError, OverflowError):
                continue
        self._index = index
        return newest
