"""Ground-truth accuracy task, loaded only by the acceptance worker mount."""
import tempfile
from pathlib import Path
from backend import ocr_engine
from ocr_benchmark import fixture, distance


def hardware():
    import os
    import cv2
    import onnxruntime
    return dict(logical_cpus=os.cpu_count(),opencv_threads=cv2.getNumThreads(),
                providers=onnxruntime.get_available_providers(),
                cpu_quota=Path("/sys/fs/cgroup/cpu.max").read_text().strip(),
                memory_limit=Path("/sys/fs/cgroup/memory.max").read_text().strip())


def run():
    import socket
    results=[]
    with tempfile.TemporaryDirectory() as root:
        for name,options in [("dosages",{}),("faint",{"faint":True}),("rotated",{"rotated":True}),
                             ("table",{"table":True}),("columns",{"columns":True})]:
            path=Path(root)/(name+".pdf")
            expected=fixture(path,**options)
            result=ocr_engine.infer_page(path,1,lambda:None)
            actual=" ".join(result["text"].replace(" | "," ").split())
            results.append(dict(fixture=name,expected=expected,actual=actual,success=result["success"],
                                cer=distance(expected,actual)/len(expected),
                                wer=distance(expected.split(),actual.split())/len(expected.split()),
                                exact_match=actual==expected,seconds=result["processing_time_ms"]/1000))
    return dict(worker=socket.gethostname(),hardware=hardware(),model_tier=result["model_tier"],results=results,
                table_exact_match=next(r["exact_match"] for r in results if r["fixture"]=="table"))
