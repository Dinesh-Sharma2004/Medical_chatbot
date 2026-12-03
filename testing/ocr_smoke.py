"""Live queue -> PaddleOCR -> FastEmbed -> FAISS verification; synthetic accounts only.

Run inside API container with the testing directory mounted at /testing.
Does not delete any uploaded originals or volumes and never calls a model provider.
"""
import io
import json
import os
import secrets
import time
import uuid
from pathlib import Path

import fitz
import httpx
from backend import rag_chain as rc


def fixture():
    with fitz.open() as pdf:
        page=pdf.new_page(width=500,height=260)
        page.insert_text((30,60),"Native anatomy lecture: the heart has four chambers.",fontsize=16)
        with fitz.open() as scan:
            page=scan.new_page(width=500,height=260)
            page.insert_text((30,60),"Amoxicillin 250 mg",fontsize=20)
            page.insert_text((30,100),"Dose: 0.5 ml twice daily",fontsize=18)
            image=page.get_pixmap(dpi=180).tobytes("png")
        page=pdf.new_page(width=500,height=260)
        page.insert_image(page.rect,stream=image)
        pdf.new_page(width=500,height=260)
        page=pdf.new_page(width=500,height=260)
        page.draw_rect(fitz.Rect(40,40,450,200),color=(0,0,0),fill=(0,0,0))
        return pdf.tobytes()


def main():
    with httpx.Client(base_url=os.getenv("OCR_SMOKE_BASE","http://frontend:8080"),timeout=30,trust_env=False) as client:
        def api(method,path,**kwargs):
            response=client.request(method,"/api"+path,**kwargs)
            response.raise_for_status()
            return response.json()
        account=api("POST","/auth/register",json={"email":uuid.uuid4().hex+"@example.invalid",
            "password":secrets.token_urlsafe(20),"name":"Synthetic OCR validation"})
        client.headers["Authorization"]="Bearer "+account["token"]
        blob=fixture()
        with fitz.open() as digital:
            page=digital.new_page()
            page.insert_text((30,60),"Native second document: cardiac anatomy review.")
            second_blob=digital.tobytes()
        ticket=api("POST","/storage/prepare-upload",json={"files":[
            {"filename":"ocr-mixed.pdf","size_bytes":len(blob),"pages":4},
            {"filename":"digital.pdf","size_bytes":len(second_blob),"pages":1}]})
        started=time.monotonic()
        job=api("POST","/upload/batch",files=[("files",("ocr-mixed.pdf",blob,"application/pdf")),
                ("files",("digital.pdf",second_blob,"application/pdf"))],data={"reservation_id":ticket["reservation_id"]})
        deadline=time.monotonic()+300
        while time.monotonic()<deadline:
            state=api("GET","/ingest/"+job["job_id"])
            if state["status"] in {"completed","error","canceled"}:
                break
            time.sleep(1)
        assert state["status"]=="completed", state
        assert (state["native_pages"],state["ocr_attempted_pages"],state["ocr_recovered_pages"],state["blank_pages"],state["skipped_page_count"])==(2,2,1,1,1),state
        doc=api("GET","/documents/"+job["document_ids"][0])
        assert doc["extraction_summary"]["ocr_recovered_pages"]==1
        assert doc["skipped_pages"]==[4]
        owner=account["user"]["id"]
        store=rc.FAISS.load_local(rc.collection_index(owner),rc.Resources.embeddings(),allow_dangerous_deserialization=True)
        matches=store.similarity_search("Amoxicillin dosage 0.5 ml",k=3,filter={"document_id":doc["id"]})
        recovered=next(d for d in matches if d.metadata.get("extraction_method")=="paddleocr")
        assert "0.5 ml" in recovered.page_content
        assert recovered.metadata["user_id"]==owner
        assert recovered.metadata["page_label"]==2
        assert "0.5 ml" in rc.load_fulltext_for_doc(recovered)
        source=rc.source_from_doc_score(recovered,1.0,"Amoxicillin dosage")
        assert source["page"]==2
        assert client.get("/api/pdf/"+source["doc_id"]).content.startswith(b"%PDF")
        assert not store.similarity_search("dosage",k=3,filter={"document_id":"other-document"})
        artifacts=list(Path(rc.collection_root(owner),"fulltext").glob("*.ocr.json"))
        raw=next(r for p in artifacts if (r:=json.loads(p.read_text()))["success"])
        second=api("POST","/auth/register",json={"email":uuid.uuid4().hex+"@example.invalid",
            "password":secrets.token_urlsafe(20),"name":"OCR isolation validation"})
        client.headers["Authorization"]="Bearer "+second["token"]
        assert client.get("/api/pdf/"+source["doc_id"]).status_code==404
        ingestion_seconds=time.monotonic()-started
        ticket=api("POST","/storage/prepare-upload",json={"files":[{"filename":"cancel.pdf","size_bytes":len(blob),"pages":4}]})
        canceled=api("POST","/upload/batch",files={"files":("cancel.pdf",blob,"application/pdf")},data={"reservation_id":ticket["reservation_id"]})
        deadline=time.monotonic()+90
        while time.monotonic()<deadline:
            current=api("GET","/ingest/"+canceled["job_id"])
            if current.get("stage") in {"waiting_ocr","ocr_processing","ocr_retry"}:
                break
            assert current["status"] not in {"completed","error","canceled"},current
            time.sleep(0.1)
        assert current.get("stage") in {"waiting_ocr","ocr_processing","ocr_retry"},current
        api("POST","/upload/cancel/"+canceled["job_id"])
        time.sleep(3)
        canceled_doc=api("GET","/documents/"+canceled["document_ids"][0])
        assert canceled_doc["status"]=="canceled" and canceled_doc["chunks"]==0
        assert rc.collection_index(second["user"]["id"]) is None
        print(json.dumps({"success":True,"elapsed_seconds":time.monotonic()-started,
                          "ingestion_verification_seconds":ingestion_seconds,"cancellation_during_ocr":True,
                          "native_pages":state["native_pages"],"ocr_recovered_pages":state["ocr_recovered_pages"],
                          "blank_pages":state["blank_pages"],"chunks":doc["chunks"],"vectors":store.index.ntotal,
                          "skipped_page_count":state["skipped_page_count"],
                          "ocr_ms":raw["processing_time_ms"],"queue_wait_ms":raw["queue_wait_ms"],
                          "citations_fulltext_filtering_isolation":True}))


if __name__=="__main__":
    main()
