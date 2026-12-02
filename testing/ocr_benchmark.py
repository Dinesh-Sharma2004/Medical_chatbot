"""Time a single PDF page range. Run in separate processes for fair worker counts."""
import argparse
import hashlib
import json
from pathlib import Path
import tempfile
import os
import time

from PIL import Image, ImageDraw, ImageFont
from backend import ingest


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--pages", type=int, default=8)
    args = parser.parse_args()
    Image.init()
    font = ImageFont.load_default(size=30)
    with tempfile.TemporaryDirectory() as root:
        path = Path(root) / "lecture.pdf"
        images = []
        for i in range(args.pages):
            image = Image.new("RGB", (850, 220), "white")
            draw = ImageDraw.Draw(image)
            draw.text((25, 25), f"ANATOMY LECTURE {i + 1}", font=font, fill="black")
            draw.text((25, 100), f"Review section {100+i}", font=font, fill="black")
            images.append(image)
        images[0].save(path, save_all=True, append_images=images[1:], resolution=150)
        for image in images:
            image.close()
        for run in range(3):
            start = time.perf_counter()
            chunks = ingest.process_pdf_range(str(path), 0, args.pages, fulltext_dir=root)
            elapsed = time.perf_counter() - start
            assert [c.metadata["page_label"] for c in chunks] == list(range(1, args.pages+1))
            assert all(c.metadata.get("ocr") for c in chunks)
            text = json.dumps([c.page_content for c in chunks], ensure_ascii=False)
            peak = Path("/sys/fs/cgroup/memory.peak")
            peak_mib = round(int(peak.read_text())/1048576,1) if peak.is_file() else None
            print(json.dumps(dict(run=run, workers=os.getenv("OCR_MAX_WORKERS","1"), peak_mib=peak_mib, pages=args.pages, seconds=round(elapsed,3),
                                  digest=hashlib.sha256(text.encode()).hexdigest())), flush=True)


if __name__ == "__main__":
    main()
