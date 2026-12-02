"""Bounded, ordered coordination for CPU-isolated PDF page readers."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor, TimeoutError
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
        self.responses = ThreadPoolExecutor(thread_name_prefix="native-reader-io")

    def read(self, path, start, end, engine="pdfium"):
        child = getattr(self.local, "child", None)
        if child is None or child.poll() is not None:
            child = subprocess.Popen(
                [sys.executable, str(Path(__file__).with_name("pdf_native.py"))],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8",
            )
            self.local.child = child
            with self.lock:
                self.children.append(child)
        child.stdin.write(json.dumps([path,start,end,engine]) + "\n")
        child.stdin.flush()
        future = self.responses.submit(child.stdout.readline)
        try:
            line = future.result(timeout=60)
            if not line:
                raise OSError("Native PDF reader stopped unexpectedly")
            reply = json.loads(line)
        except json.JSONDecodeError as exc:
            raise OSError("Invalid response from native PDF reader") from exc
        except TimeoutError:
            child.kill()
            child.wait()
            raise TimeoutError("Native page reader exceeded its time limit")
        if "error" in reply:
            if reply["error"] in {"ImportError", "ModuleNotFoundError", "MemoryError", "OSError", "FileNotFoundError", "PermissionError"}:
                raise OSError("Native PDF reader unavailable: " + reply["error"])
            raise ValueError("Native PDF reader: " + reply["error"])
        return reply["pages"]

    def __enter__(self):
        return self

    def __exit__(self, *_):
        for child in self.children:
            try:
                child.stdin.close()
            except BrokenPipeError:
                pass
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
            child.stdout.close()
        self.responses.shutdown(wait=True)
