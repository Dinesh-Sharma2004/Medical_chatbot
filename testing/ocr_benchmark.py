"""Real PP-OCRv6 benchmark on reproducible, manually readable medical scan fixtures.

Run in the OCR image with /testing and the backend checkout mounted read-only.
Fixtures are synthetic, not clinical acceptance evidence.
"""
import json
import os
import resource
import tempfile
import time
from pathlib import Path

import fitz
import psutil
from backend import ocr_engine


def distance(a,b):
    row=list(range(len(b)+1))
    for i,x in enumerate(a,1):
        following=[i]
        for j,y in enumerate(b,1):
            following.append(min(following[-1]+1,row[j]+1,row[j-1]+(x!=y)))
        row=following
    return row[-1]


def fixture(path, faint=False, rotated=False, table=False, columns=False):
    with fitz.open() as source:
        page=source.new_page(width=500,height=260)
        color=(0.65,0.65,0.65) if faint else (0,0,0)
        rows=[("Amoxicillin 250 mg",30,60),("Dose: 0.5 ml twice daily",30,100),
              ("Sodium chloride 0.9%",30,140)]
        if table:
            rows=[("Drug",30,60),("Dose",300,60),("Insulin",30,100),("0.5 IU",300,100),
                  ("Heparin",30,140),("500 IU",300,140)]
        if columns:
            rows=[("Left column clinical notes describe",20,60),("the anatomy of the human heart.",20,90),
                  ("Right column clinical notes describe",270,60),("the anatomy of the human lung.",270,90)]
        for text,x,y in rows:
            page.insert_text((x,y),text,fontsize=11 if columns else 18,color=color)
        pix=page.get_pixmap(dpi=180)
        with fitz.open() as scan:
            target=scan.new_page(width=500,height=260)
            target.insert_image(target.rect,stream=pix.tobytes("png"))
            if rotated:
                target.set_rotation(90)
            scan.save(path)
    if columns:
        return " ".join(t for t,_,_ in rows)
    return " ".join(t for t,_,_ in rows)


def main():
    process=psutil.Process()
    cpu_start=sum(process.cpu_times()[:2])
    started=time.monotonic()
    ocr_engine.model()
    results=[]
    with tempfile.TemporaryDirectory() as root:
        for name,options in [("dosages",{}),("faint",{"faint":True}),("rotated",{"rotated":True}),
                             ("table",{"table":True}),("columns",{"columns":True}),("forced_retry",{})]:
            path=Path(root)/(name+".pdf")
            expected=fixture(path,**options)
            previous=os.environ.get("OCR_MIN_CONFIDENCE")
            if name=="forced_retry":
                os.environ["OCR_MIN_CONFIDENCE"]="1.0"
            try:
                result=ocr_engine.infer_page(path,1,lambda:None)
            finally:
                if previous is None:
                    os.environ.pop("OCR_MIN_CONFIDENCE",None)
                else:
                    os.environ["OCR_MIN_CONFIDENCE"]=previous
            if name=="forced_retry":
                assert len(result["attempts"])==2
                assert result["attempts"][1]["render_dpi"]>result["attempts"][0]["render_dpi"]
                assert result["outcome"]=="low_confidence"
            actual=" ".join(result["text"].replace(" | "," ").split())
            results.append(dict(fixture=name,expected=expected,actual=actual,success=result["success"],
                                confidence=result["confidence"],warnings=result["warnings"],
                                attempts=len(result["attempts"]),
                                seconds=result["processing_time_ms"]/1000,
                                cer=distance(expected,actual)/len(expected),
                                wer=distance(expected.split(),actual.split())/len(expected.split())))
            print(json.dumps(results[-1]),flush=True)
    elapsed=time.monotonic()-started
    print(json.dumps(dict(initialization_seconds=ocr_engine.initialization_seconds,total_seconds=elapsed,
                         average_page_seconds=sum(r["seconds"] for r in results)/len(results),
                         peak_rss_mib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024,
                         cpu_percent=100*(sum(process.cpu_times()[:2])-cpu_start)/elapsed,
                         results=results)),flush=True)


if __name__=="__main__":
    main()
