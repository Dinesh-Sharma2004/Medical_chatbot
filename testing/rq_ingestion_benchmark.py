"""Measure real parallel uploads via the running Compose gateway; only synthetic PDFs."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import io
import json
import time
import uuid

import httpx
from pypdf import PdfReader, PdfWriter
from testing.compose_smoke import text_pdf


def run(base, workers, pages):
    with httpx.Client(base_url=base,timeout=120,trust_env=False) as client:
        def api(method,path,**kwargs):
            response=client.request(method,"/api"+path,**kwargs)
            response.raise_for_status()
            return response.json()
        ready=api("GET","/ready")
        assert ready["detail"]["queue"]["workers"] >= workers
        account=api("POST","/auth/register",json={"email":uuid.uuid4().hex+"@example.invalid",
            "password":uuid.uuid4().hex,"name":"Parallel ingestion benchmark"})
        client.headers["Authorization"]="Bearer "+account["token"]
        def upload(i):
            writer=PdfWriter()
            for _ in range(pages):
                writer.add_page(PdfReader(io.BytesIO(text_pdf())).pages[0])
            writer.add_metadata({"/Title":str(i)})
            data=io.BytesIO()
            writer.write(data)
            name=f"lecture-{i}.pdf"
            reservation=api("POST","/storage/prepare-upload",json={"files":[
                {"filename":name,"size_bytes":data.tell(),"pages":pages}]})
            return api("POST","/upload/batch",files={"files":(name,data.getvalue(),"application/pdf")},
                       data={"reservation_id":reservation["reservation_id"]})
        start=time.monotonic()
        with ThreadPoolExecutor(2) as pool:
            jobs=list(pool.map(upload,range(2)))
        overlapping=False
        while time.monotonic()-start<600:
            states=[api("GET","/upload/status/"+job["job_id"]) for job in jobs]
            assert all(s["status"] not in {"error","canceled"} for s in states),[s["detail"] for s in states]
            overlapping |= all(s["status"] in {"processing","committing"} for s in states)
            if all(s["status"]=="completed" for s in states):
                break
            time.sleep(.25)
        else:
            raise TimeoutError("RQ ingestion")
        docs=api("GET","/documents")["documents"]
        assert len(docs)==2 and all(d["chunks"]==pages==d["embeddings"] for d in docs)
        assert all(d["index_expires_at"]-d["indexed_at"]==7200 for d in docs)
        elapsed=time.monotonic()-start
        names={s["worker"] for s in states}
        if workers>1:
            assert overlapping and len(names)==2
        print("RQBENCH "+json.dumps(dict(workers=len(names),overlap=overlapping,seconds=round(elapsed,3),
            pages_s=round(2*pages/elapsed,2),documents_hour=round(7200/elapsed,1),
            index_bytes=sum(d["index_size_bytes"] for d in docs),
            peak_worker_mib=[s.get("peak_worker_mib") for s in states],
            job_seconds=[s.get("worker_seconds") for s in states])),flush=True)
        for doc in docs:
            api("DELETE","/documents/"+doc["id"])

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--base",default="http://localhost:8080")
    parser.add_argument("--workers",type=int,default=1)
    parser.add_argument("--pages",type=int,default=16)
    args=parser.parse_args()
    run(args.base,args.workers,args.pages)

