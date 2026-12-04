"""Download pinned public benchmark sources used by medical_eval_dataset.py."""

from __future__ import annotations

import hashlib
import json
import urllib.parse
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parent / "benchmarks" / "medical_pipeline" / "source"
PUBMEDQA_REVISION = "1cbae8e92f72f20c8d3747cbb3bf5bc53554d997"
MEDMCQA_REVISION = "91c6572c454088bf71b679ad90aa8dffcd0d5868"
EXPECTED = {
    "medquad-master.zip": "45aeef400844f3551a7862c3378cc9edf72818ef09d6c1d400f227207ee5179d",
    "pubmedqa-labeled.json": "8b3276be8942ebbd77f3ddcda12c1749bf0e490045a736fd8438ee40cf37a41d",
    "medmcqa-original-test.json": "5b06a4396c0fa15802288d2dabd903ac215ff41a3f1d5aacdb1cedd3e51035db",
}


def get(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "Medibot-Evaluation/1.0"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


def verified_file(name: str, url: str):
    path = ROOT / name
    content = path.read_bytes() if path.exists() else get(url)
    actual = hashlib.sha256(content).hexdigest()
    if actual != EXPECTED[name]:
        raise ValueError(f"{name}: SHA-256 mismatch; source changed ({actual})")
    if not path.exists():
        path.write_bytes(content)
    print(f"Verified {name}: {actual}")


def medmcqa():
    path = ROOT / "medmcqa-original-test.json"
    if path.exists():
        rows = json.loads(path.read_text(encoding="utf-8"))
    else:
        rows = []
        for offset in range(0, 4183, 100):
            params = urllib.parse.urlencode({
                "dataset": "openlifescienceai/medmcqa", "config": "default",
                "split": "validation", "revision": MEDMCQA_REVISION,
                "offset": offset, "length": min(100, 4183 - offset),
            })
            page = json.loads(get("https://datasets-server.huggingface.co/rows?" + params))
            if page["num_rows_total"] != 4183:
                raise ValueError("MedMCQA original-test row count changed")
            rows.extend(entry["row"] for entry in page["rows"])
        path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    actual = hashlib.sha256(path.read_bytes()).hexdigest()
    if actual != EXPECTED["medmcqa-original-test.json"]:
        raise ValueError(f"MedMCQA SHA-256 mismatch; source changed ({actual})")
    if len(rows) != 4183 or len({r["id"] for r in rows}) != 4183:
        raise ValueError("MedMCQA source is incomplete or has duplicate IDs")
    print(f"Verified medmcqa-original-test.json: {len(rows)} rows, SHA-256 {actual}")


if __name__ == "__main__":
    ROOT.mkdir(parents=True, exist_ok=True)
    # Archive path is kept as master because changing the ref changes ZIP entry names and bytes.
    # The SHA-256 above prevents silently adopting a newer revision.
    verified_file("medquad-master.zip", "https://github.com/abachaa/MedQuAD/archive/refs/heads/master.zip")
    verified_file("pubmedqa-labeled.json", f"https://raw.githubusercontent.com/pubmedqa/pubmedqa/{PUBMEDQA_REVISION}/data/ori_pqal.json")
    medmcqa()
