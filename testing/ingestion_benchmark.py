"""Linux benchmark with synthetic PDFs, real native extraction, FastEmbed and FAISS."""
import hashlib
import io
import json
import os
from pathlib import Path
import resource
import tempfile
import time
import threading

from pypdf import PdfReader, PdfWriter
from testing.compose_smoke import text_pdf, scan_pdf


def main():
    with tempfile.TemporaryDirectory() as scratch:
        os.environ.update(DB_FAISS_BASE=scratch, RAG_WARMUP_ON_INGEST="false")
        from backend import ingest
        from langchain_community.vectorstores import FAISS

        native, scan = text_pdf(), scan_pdf()
        for name, layouts in [("small", [[native]*3]), ("large", [[native]*96]),
                              ("scan", [[scan]*2]), ("mixed", [[native,scan,native]]),
                              ("multi", [[native]*16,[native]*12])]:
            paths = []
            for i, pages in enumerate(layouts):
                path = Path(scratch)/f"{name}-{i}.pdf"
                writer = PdfWriter()
                for page in pages:
                    writer.add_page(PdfReader(io.BytesIO(page)).pages[0])
                writer.write(path)
                paths.append(str(path))
            phases = []
            def observe(pct, detail):
                phases.append((round(time.monotonic()-start,3),pct,detail))
            cgroup = Path("/sys/fs/cgroup")
            def usage():
                return int(dict(line.split() for line in (cgroup/"cpu.stat").read_text().splitlines())["usage_usec"])/1e6
            memory = []
            stop = threading.Event()
            def sample():
                while not stop.is_set():
                    memory.append(int((cgroup/"memory.current").read_text())/1048576)
                    stop.wait(.1)
            monitor=threading.Thread(target=sample,daemon=True)
            group_cpu=usage()
            monitor.start()
            start, cpu = time.monotonic(), time.process_time()
            result = ingest.create_vector_store(paths, progress_cb=observe)
            duration = time.monotonic()-start
            stop.set()
            monitor.join()
            cpu_percent=100*(usage()-group_cpu)/duration
            if name == "mixed":
                assert result and result["skipped_pages"][0]["pages"] == [2]
            if name == "scan":
                assert not result and "No usable text" in str(result["failed_batches"])
                continue
            if not result:
                raise RuntimeError(result)
            store = FAISS.load_local(ingest.DB_FAISS_PATH, ingest.rc.Resources.embeddings(),allow_dangerous_deserialization=True)
            docs = [store.docstore.search(store.index_to_docstore_id[i]) for i in range(store.index.ntotal)]
            keys = [(d.metadata["pdf_index"],d.metadata["page_number"],d.metadata["chunk_index"]) for d in docs]
            assert keys == sorted(keys) and len(set(keys)) == len(keys)
            assert len({k[:2] for k in keys}) == sum(map(len, layouts))
            digest = hashlib.sha256(json.dumps([(k,d.page_content) for k,d in zip(keys,docs)]).encode()).hexdigest()
            print("BENCH "+json.dumps(dict(case=name,seconds=round(duration,3),pages_s=round(len(set(k[:2] for k in keys))/duration,2),
                cpu_seconds=round(time.process_time()-cpu,3),cpu_percent=round(cpu_percent,1),cgroup_peak_mib=round(max(memory),1),peak_parent_mib=round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024,1),
                peak_child_mib=round(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss/1024,1),chunks=len(keys),
                index_bytes=sum(p.stat().st_size for p in Path(ingest.DB_FAISS_PATH).iterdir()),digest=digest,phases=phases)),flush=True)

if __name__=="__main__":
    main()
