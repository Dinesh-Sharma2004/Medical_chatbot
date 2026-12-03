"""Real 106-page upload, concurrent ranges, ordered FAISS and medical OCR metrics."""
import argparse
import json
import secrets
import statistics
import time
import uuid
from pathlib import Path
import fitz
import httpx
from backend import rag_chain as rc
from backend.ocr_queue import connection


def distance(a, b):
    row = list(range(len(b)+1))
    for i,x in enumerate(a,1):
        following = [i]
        for j,y in enumerate(b,1):
            following.append(min(following[-1]+1,row[j]+1,row[j-1]+(x!=y)))
        row = following
    return row[-1]


def fixture(scanned=False):
    expected = {}
    with fitz.open() as pdf:
        for number in range(1,107):
            page = pdf.new_page(width=500 if scanned else 420,height=230 if scanned else 160)
            lines = [f"Medical page {number}.","Amoxicillin 250 mg.","Dose 0.5 ml twice daily.","Sodium chloride 0.9%."] if scanned else [f"Medical page {number}. Dose 0.5 ml."]
            text = " ".join(lines)
            if not scanned and number == 105:
                continue
            if not scanned and number == 104:
                page.draw_rect(fitz.Rect(20,20,400,140),color=(0,0,0),fill=(0,0,0))
                continue
            expected[number] = text
            if (number <= 2 if scanned else number % 2):
                for i,line in enumerate(lines):
                    page.insert_text((25,50+i*40),line,fontsize=18)
            else:
                with fitz.open() as source:
                    scan = source.new_page(width=page.rect.width,height=page.rect.height)
                    for i,line in enumerate(lines):
                        scan.insert_text((25,50+i*40),line,fontsize=18)
                    page.insert_image(page.rect,stream=scan.get_pixmap(dpi=150).tobytes("png"))
        return pdf.tobytes(deflate=True), expected


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workers",type=int,required=True)
    parser.add_argument("--faults",action="store_true")
    parser.add_argument("--scanned",action="store_true")
    parser.add_argument("--range-size",type=int,default=10)
    parser.add_argument("--repetitions",type=int,default=1)
    args = parser.parse_args()
    from rq import Queue
    queue=Queue("ocr-acceptance",connection=connection())
    warm=[queue.enqueue("ocr_accuracy_task.run",job_timeout=120,result_ttl=3600) for _ in range(args.workers)]
    deadline=time.monotonic()+180
    while time.monotonic()<deadline:
        states=[j.get_status(refresh=True) for j in warm]
        assert not any(s=="failed" for s in states), [(j.id,j.exc_info) for j in warm]
        if all(s=="finished" for s in states):
            break
        time.sleep(0.5)
    assert all(j.get_status(refresh=True)=="finished" for j in warm)
    accuracy=[j.return_value() for j in warm]
    assert len({r["worker"] for r in accuracy})==args.workers
    runs=[]
    for repetition in range(args.repetitions):
        result=run(args)
        result["repetition"]=repetition+1
        runs.append(result)
        print(json.dumps(result),flush=True)
    times=[r["input_ready_to_publication_seconds"] for r in runs]
    print(json.dumps(dict(repetitions=len(runs),accuracy=accuracy,median_seconds=statistics.median(times),worst_seconds=max(times),
                         time_target_met=args.scanned and all(t<30 for t in times),
                         target_30s_met=args.scanned and all(t<30 for t in times) and
                         all(r["cer"]==0 and r["wer"]==0 and not r["error_pages"] and not r["skipped_pages"] for r in runs) and
                         all(a["table_exact_match"] for a in accuracy),runs=runs)),flush=True)


def run(args):
    blob,expected = fixture(args.scanned)
    with fitz.open() as pdf:
        pdf.new_page().insert_text((30,60),"Second document medical summary")
        second = pdf.tobytes()
    with httpx.Client(base_url="http://frontend:8080",timeout=60,trust_env=False) as client:
        def api(method,path,**kwargs):
            response = client.request(method,"/api"+path,**kwargs)
            response.raise_for_status()
            return response.json()
        account = api("POST","/auth/register",json={"email":uuid.uuid4().hex+"@example.invalid",
            "password":secrets.token_urlsafe(20),"name":"106 page OCR acceptance"})
        client.headers["Authorization"] = "Bearer "+account["token"]
        connection().set("medibot:ocr:acceptance-owner:"+account["user"]["id"],"1",ex=7200)
        files = [("mixed-106.pdf",blob,106),("second.pdf",second,1)]
        if args.scanned:
            files=files[:1]
        ticket = api("POST","/storage/prepare-upload",json={"files":[
            dict(filename=name,size_bytes=len(data),pages=pages) for name,data,pages in files]})
        if args.scanned:
            files=files[:1]
        started = time.monotonic()
        job = api("POST","/upload/batch",files=[("files",(name,data,"application/pdf")) for name,data,_ in files],
                  data={"reservation_id":ticket["reservation_id"]})
        deadline = time.monotonic()+1200
        peak_live_rss=0
        while time.monotonic() < deadline:
            state = api("GET","/ingest/"+job["job_id"])
            redis=connection()
            samples=[json.loads(redis.get(k) or "{}") for k in redis.scan_iter("medibot:ocr:metrics:*")]
            peak_live_rss=max(peak_live_rss,sum(s.get("rss_mib",0) for s in samples if s.get("queue")=="ocr-acceptance"))
            if state["status"] in {"completed","error","canceled"}:
                break
            time.sleep(1)
        elapsed = time.monotonic()-started
        assert state["status"] == "completed", state
        report = state["file_outcomes"][0]
        ranges = report["ocr_ranges"]
        assert [(r["range_start"],r["range_end"]) for r in ranges] == [(n,min(106,n+args.range_size-1)) for n in range(1,107,args.range_size)]
        assert all(r["state"] in {"completed","partially_completed"} for r in ranges)
        assert report["blank_pages"] == ([] if args.scanned else [105]) and report["skipped"] == ([] if args.scanned else [104])
        assert report["error_pages"] == ([42] if args.faults else [])
        if args.faults:
            expected.pop(42)
            assert ranges[1]["finished_at"] < ranges[0]["finished_at"], ranges
            assert ranges[1]["checkpoint_hits"] == 1, ranges[1]
            assert connection().get(f"medibot:ocr:acceptance:{job['job_id']}:{job['document_ids'][0]}:22") == b"1"
        assert report["extracted_pages"]+len(report["blank_pages"])+len(report["skipped"])+len(report["error_pages"]) == 106
        events = sorted([(r["started_at"],1) for r in ranges]+[(r["finished_at"],-1) for r in ranges])
        active = maximum = 0
        for _,delta in events:
            active += delta
            maximum = max(maximum,active)
        assert min(args.workers,2) <= maximum <= args.workers, (maximum,ranges)
        assert len({r["worker"] for r in ranges}) == args.workers
        store = rc.FAISS.load_local(rc.collection_index(account["user"]["id"]),None,allow_dangerous_deserialization=True)
        chunks = [store.docstore.search(store.index_to_docstore_id[i]) for i in range(store.index.ntotal)]
        expected_order = [(job["document_ids"][0],n) for n in sorted(expected)]
        if not args.scanned:
            expected_order.append((job["document_ids"][1],1))
        assert [(d.metadata["document_id"],d.metadata["page_label"]) for d in chunks] == expected_order
        assert [d.metadata["global_sequence"] for d in chunks] == list(range(len(chunks)))
        assert len({d.metadata["doc_id"] for d in chunks}) == len(chunks)
        char_errors = word_errors = chars = words = 0
        for d in chunks:
            if d.metadata["extraction_method"] != "paddleocr":
                continue
            actual = " ".join(rc.load_fulltext_for_doc(d).split())
            truth = expected[d.metadata["page_label"]]
            char_errors += distance(truth,actual)
            word_errors += distance(truth.split(),actual.split())
            chars += len(truth)
            words += len(truth.split())
        for number in (2,44,106):
            d = next(d for d in chunks if d.metadata["document_id"] == job["document_ids"][0] and d.metadata["page_label"] == number)
            source = rc.source_from_doc_score(d,1.0)
            assert source["page"] == number
            assert client.get("/api/pdf/"+source["doc_id"]).content == blob
        rss = {worker:max(r["peak_rss_mib"] for r in ranges if r["worker"] == worker) for worker in {r["worker"] for r in ranges}}
        span = max(r["finished_at"] for r in ranges)-min(r["started_at"] for r in ranges)
        result = dict(workers=args.workers,fault_injection=args.faults,total_pages=106 if args.scanned else 107,pdf_pages=106,
                      native_pages=state["native_pages"],ocr_pages=state["ocr_recovered_pages"],
                      skipped_pages=report["skipped"],blank_pages=report["blank_pages"],error_pages=report["error_pages"],
                      vectors=store.index.ntotal,ordered_chunks=True,correct_citations=True,
                      max_concurrent_ranges=maximum,completion_order=[r["range_start"] for r in sorted(ranges,key=lambda r:r["finished_at"])],
                      input_ready_to_publication_seconds=state.get("input_ready_to_publication_seconds",elapsed),
                      embedding_seconds=state.get("embedding_seconds"),faiss_publication_seconds=state.get("faiss_publication_seconds"),
                      peak_live_ocr_process_tree_rss_mib=peak_live_rss,ingest_peak_rss_mib=state.get("peak_worker_mib"),
                      model_initialization_seconds={r["worker"]:r.get("model_initialization_seconds") for r in ranges},
                      average_queue_wait_ms=statistics.mean(r.get("queue_wait_ms",0) for r in ranges),
                      ingestion_seconds=elapsed,ocr_span_seconds=span,ocr_pages_per_minute=state["ocr_recovered_pages"]*60/span,
                      peak_rss_mib_per_worker=rss,sum_worker_peak_rss_mib=sum(rss.values()),
                      ocr_cpu_percent_one_core=sum(r["cpu_seconds"] for r in ranges)*100/span,
                      cer=char_errors/chars,wer=word_errors/words,ranges=ranges)
        raw=[json.loads(p.read_text()) for p in Path(rc.collection_root(account["user"]["id"]),"fulltext").glob("*.ocr.json")]
        result["stage_work_ms"]={k:sum(r.get("timings",{}).get(k,0) or 0 for r in raw) for k in
                                 ("pdf_loading_ms","render_ms","render_wait_ms","preprocessing_ms","inference_ms","detection_ms","recognition_ms","collection_ms")}
        result["dosage_accuracy"]=sum("0.5 ml" in r["text"] for r in raw if r["success"])/max(1,sum(r["success"] for r in raw))
        result["model_tier"]=next((r["model_tier"] for r in raw),None)
        return result


if __name__ == "__main__":
    main()
