"""Bounded, ordered coordination for CPU-isolated PDF page readers."""
from collections import deque
import json
import subprocess
import sys
import threading
from pathlib import Path


def ordered_window(pool, fn, items, limit, check):
    """Keep at most limit futures (including finished results waiting for an earlier range)."""
    items = iter(items)
    pending = deque()
    try:
        while True:
            while len(pending) < limit:
                check()
                try:
                    item = next(items)
                except StopIteration:
                    break
                pending.append(pool.submit(fn, item))
            if not pending:
                return
            check()
            yield pending.popleft().result()
    finally:
        for future in pending:
            future.cancel()


class NativeReaders:
    """One lightweight PDFium subprocess per extraction thread, reused for this job."""
    def __init__(self):
        self.local = threading.local()
        self.children = []
        self.lock = threading.Lock()

    def read(self, path, start, end):
        child = getattr(self.local, "child", None)
        if child is None:
            child = subprocess.Popen(
                [sys.executable, str(Path(__file__).with_name("pdf_native.py"))],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8",
            )
            self.local.child = child
            with self.lock:
                self.children.append(child)
        child.stdin.write(json.dumps([path,start,end]) + "\n")
        child.stdin.flush()
        reply = json.loads(child.stdout.readline())
        if "error" in reply:
            raise ValueError("Native PDF reader: " + reply["error"])
        return reply["pages"]

    def __enter__(self):
        return self

    def __exit__(self, *_):
        for child in self.children:
            child.stdin.close()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
            child.stdout.close()

