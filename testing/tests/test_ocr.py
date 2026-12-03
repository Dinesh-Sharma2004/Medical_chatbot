"""OCR boundaries and medical text integrity, without downloading models in unit tests."""
import hashlib
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from backend import ingest, ocr_queue
from backend.ocr_engine import quality, reading_order
from pypdf import PdfReader, PdfWriter
from testing.compose_smoke import text_pdf, scan_pdf


class OcrTests(unittest.TestCase):
    def test_medical_numbers_are_not_rewritten_and_uncertainty_is_flagged(self):
        text = "Amoxicillin 0.5 ml 250 mg 10%"
        lines = [{"text":text,"confidence":0.7,"box":[0,0,300,20]}]
        actual, _ = reading_order(lines)
        success, confidence, warnings = quality(actual,lines)
        self.assertEqual(actual,text)
        self.assertTrue(success)
        self.assertLess(confidence,0.85)
        self.assertTrue(any("numerical" in w for w in warnings))
        self.assertFalse(quality("",[])[0])

    def test_table_cells_stay_with_their_rows(self):
        lines = [{"text":text,"confidence":0.99,"box":[x,y,x+70,y+15]}
                 for text,x,y in [("Drug",0,0),("Dose",200,0),("Insulin",0,25),("0.5 IU",200,25)]]
        text,warnings = reading_order(list(reversed(lines)))
        self.assertEqual(text,"Drug | Dose\nInsulin | 0.5 IU")
        self.assertTrue(warnings)

    def test_document_path_and_parent_ownership(self):
        with tempfile.TemporaryDirectory() as root, patch.dict("os.environ",{"DATA_DIR":root}):
            owner = "synthetic-owner"
            path = Path(root)/"uploads"/hashlib.sha256(owner.encode()).hexdigest()/"abc.pdf"
            parent = dict(status="processing",owner_user_id=owner,document_ids=["abc"],files=[str(path)])
            redis = Mock()
            with patch.object(ocr_queue,"connection",return_value=redis):
                redis.get.return_value=json.dumps(parent)
                self.assertEqual(ocr_queue.authorized_pdf("job","abc"),path.resolve())
                with self.assertRaises(PermissionError):
                    ocr_queue.authorized_pdf("job","../../other")
                parent["files"]=[str(Path(root)/"other.pdf")]
                redis.get.return_value=json.dumps(parent)
                with self.assertRaises(PermissionError):
                    ocr_queue.authorized_pdf("job","abc")
                parent["status"]="canceled"
                redis.get.return_value=json.dumps(parent)
                with self.assertRaises(InterruptedError):
                    ocr_queue.authorized_pdf("job","abc")

    def test_mixed_native_ocr_blank_order_and_fulltext(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/"abc.pdf"
            pdf=PdfWriter()
            pdf.add_page(PdfReader(io.BytesIO(text_pdf())).pages[0])
            pdf.add_page(PdfReader(io.BytesIO(scan_pdf())).pages[0])
            pdf.add_page(PdfReader(io.BytesIO(text_pdf())).pages[0])
            pdf.add_page(PdfReader(io.BytesIO(scan_pdf())).pages[0])
            pdf.add_blank_page(500,300)
            pdf.write(path)
            result=dict(page_number=2,success=True,text="Medical dosage 0.5 ml",confidence=0.99,
                        warnings=[],model_tier="small",outcome="ocr_extracted")
            outcomes={"blank":[],"skipped":[]}
            ingest._range_local.parent_id="parent"
            try:
                with patch.dict("os.environ",{"OCR_ENABLED":"true"}), patch.object(ocr_queue,"recognize_range",return_value={"state":"completed","pages":[dict(result,page_number=4),result]}) as recognize:
                    chunks=ingest.process_pdf_range(str(path),0,5,fulltext_dir=root,page_outcomes=outcomes)
                self.assertEqual([c.metadata["page_label"] for c in chunks],[1,2,3,4])
                self.assertEqual(recognize.call_count,1)
                self.assertEqual(recognize.call_args.args[4],[2,4])
                self.assertEqual(outcomes["blank"],[5])
                self.assertEqual(outcomes["skipped"],[])
                self.assertIn("0.5 ml",(Path(root)/"abc.pdf__p2.txt").read_text())
                self.assertEqual(chunks[1].metadata["extraction_method"],"paddleocr")
            finally:
                ingest._range_local.parent_id=None

    def test_cancellation_does_not_enqueue(self):
        canceled=threading.Event()
        canceled.set()
        with patch.object(ocr_queue,"Queue") as queue:
            with self.assertRaises(ingest.IngestCancelled):
                ocr_queue.recognize_range("parent","doc",1,1,[1],canceled)
            queue.assert_not_called()

    def test_worker_failure_is_not_a_skipped_page(self):
        task=Mock()
        task.get_status.return_value="failed"
        task.exc_info="Injected worker crash"
        with patch.object(ocr_queue,"authorized_pdf",return_value=Path("owned.pdf")), patch.object(ocr_queue,"connection") as redis, patch.object(ocr_queue,"Queue") as queue:
            queue.return_value.enqueue.return_value=task
            redis.return_value.get.return_value=None
            result=ocr_queue.recognize_range("parent","doc",1,1,[1],None)
            self.assertEqual(result["state"],"failed")
            self.assertEqual(result["pages"][0]["outcome"],"extraction_error")

    def test_queue_timeout_is_not_a_skipped_page(self):
        task=Mock()
        task.get_status.return_value="queued"
        clock=[0]
        with patch.object(ocr_queue,"authorized_pdf",return_value=Path("owned.pdf")), patch.object(ocr_queue,"connection") as redis, patch.object(ocr_queue,"Queue") as queue, patch.object(ocr_queue.time,"monotonic",side_effect=lambda:clock[0]), patch.object(ocr_queue.time,"sleep",side_effect=lambda _:clock.__setitem__(0,clock[0]+1000)):
            queue.return_value.enqueue.return_value=task
            redis.return_value.get.return_value=None
            result=ocr_queue.recognize_range("parent","doc",1,1,[1],None)
            self.assertEqual(result["state"],"timed_out")
            self.assertEqual(result["pages"][0]["outcome"],"extraction_error")
            task.cancel.assert_called_once()

    def test_range_rejects_missing_duplicate_foreign_and_misnumbered_pages(self):
        payload=dict(ingestion_job_id="job",document_id="doc",pages=[21,22])
        results=[dict(ingestion_job_id="job",document_id="doc",page_number=n,result_key=f"doc:{n}") for n in [22,21]]
        self.assertEqual([r["page_number"] for r in ocr_queue.validate_results(payload,results)],[21,22])
        for invalid in [results[:1],results+[results[0]],[dict(results[0],document_id="other"),results[1]],
                        [dict(results[0],ingestion_job_id="other"),results[1]]]:
            with self.assertRaises(ValueError):
                ocr_queue.validate_results(payload,invalid)

    def test_worker_resume_reuses_successful_page_checkpoint(self):
        from backend import ocr_worker
        payload=dict(task_id="range",ingestion_job_id="job",document_id="doc",pdf_path="owned.pdf",
                     range_start=1,range_end=3,page_offset=0,pages=[1,2,3],cancellation_job_id="job",
                     cancellation_key="medibot:ocr:canceled:range")
        checkpoint={}
        redis=Mock()
        redis.exists.return_value=False
        redis.get.side_effect=lambda key:checkpoint.get(key)
        redis.set.side_effect=lambda key,value,**kw:checkpoint.update({key:value})
        calls=[]
        def infer(parent,document,number,check,rendered=None):
            calls.append(number)
            if calls==[1,2]:
                raise OSError("Injected infrastructure interruption")
            return dict(success=True,outcome="ocr_extracted",page_number=number,text=f"Page {number}")
        with patch.object(ocr_worker,"authorized_pdf",return_value="owned.pdf"), patch.object(ocr_worker,"connection",return_value=redis), patch.object(ocr_worker,"get_current_job",return_value=None), patch.object(ocr_worker,"extract_page",side_effect=infer), patch.object(ocr_worker,"render_pool"):
            with self.assertRaises(OSError):
                ocr_worker.extract_range(payload)
            result=ocr_worker.extract_range(payload)
        self.assertEqual(calls,[1,2,2,3])
        self.assertEqual(result["checkpoint_hits"],1)
        self.assertEqual([r["page_number"] for r in result["pages"]],[1,2,3])

    def test_rq_mixed_timezone_timestamps_do_not_fail_recognition(self):
        from datetime import datetime, timezone
        from backend import ocr_worker
        job=Mock(started_at=datetime(2026,12,3,12,0,2),
                 enqueued_at=datetime(2026,12,3,12,0,0,tzinfo=timezone.utc))
        with patch.object(ocr_worker,"authorized_pdf",return_value="owned.pdf"), patch.object(ocr_worker,"get_current_job",return_value=job), patch.object(ocr_worker.ocr_engine,"infer_page",return_value={"success":True,"text":"0.5 ml"}):
            result=ocr_worker.extract_page("parent","document",1)
        self.assertEqual(result["queue_wait_ms"],2000)
        self.assertEqual(result["text"],"0.5 ml")
