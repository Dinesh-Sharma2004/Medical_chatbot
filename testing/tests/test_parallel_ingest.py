"""Deterministic ranges, bounded results, numerical integrity and selective OCR."""
import io
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from langchain_core.documents import Document
from pypdf import PdfReader, PdfWriter

from backend import ingest
from backend.batch_pipeline import NativeReaders, ordered_window
from testing.compose_smoke import text_pdf, scan_pdf


class ParallelPipelineTests(unittest.TestCase):
    def test_isolated_readers_return_equivalent_pages_and_close(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/"native.pdf"
            writer = PdfWriter()
            for i in range(8):
                page = PdfReader(io.BytesIO(text_pdf())).pages[0]
                if i % 2:
                    page.rotate(90)
                writer.add_page(page)
            writer.write(path)
            expected = [d.page_content for d in ingest.pdfium_pdf_range(str(path),0,8)]
            barrier = threading.Barrier(2)
            with NativeReaders() as readers, ThreadPoolExecutor(2) as pool:
                def read(start):
                    barrier.wait(10)
                    return readers.read(str(path),start,start+4)
                one,two = pool.map(read,[0,4])
                self.assertEqual(one+two,expected)
                self.assertEqual(len(readers.children),2)
            self.assertTrue(all(p.poll() is not None for p in readers.children))

    def test_window_bounds_producer_and_preserves_order(self):
        consumed=[]
        def source():
            for i in range(20):
                consumed.append(i)
                yield i
        with ThreadPoolExecutor(3) as pool:
            results=ordered_window(pool,lambda n:n,source(),3,lambda:None)
            self.assertEqual(next(results),0)
            self.assertEqual(consumed,[0,1,2])
            self.assertEqual(list(results),list(range(1,20)))

    def test_reject_invalid_vector_matrix(self):
        d=Document(page_content="word",metadata={"doc_id":"a"})
        class Model:
            def embed_documents(self,texts):
                return self.response
        model=Model()
        for response in [[], [[float("nan")]], [[float("inf")]], [[]], [[1],[2]]]:
            model.response=response
            with self.assertRaisesRegex(ValueError,"Invalid vector"):
                ingest._embed_documents_parallel([d],model,None,None)

    def test_mixed_pages_blank_pages_and_ocr_failure(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/"mixed.pdf"
            writer=PdfWriter()
            writer.add_page(PdfReader(io.BytesIO(text_pdf())).pages[0])
            writer.add_blank_page(350,200)
            writer.add_page(PdfReader(io.BytesIO(scan_pdf())).pages[0])
            writer.write(path)
            with patch.object(ingest,"ocr_pdf",wraps=ingest.ocr_pdf) as ocr:
                docs=ingest.process_pdf_range(str(path),0,3,fulltext_dir=root)
                self.assertEqual([d.metadata["page_label"] for d in docs],[1,3])
                self.assertTrue(docs[1].metadata["ocr"])
                self.assertEqual([c.args[1] for c in ocr.call_args_list],[2,3])
            with patch.object(ingest,"ocr_pdf",side_effect=RuntimeError("engine interrupted")):
                with self.assertRaisesRegex(ValueError,"OCR failed on page 3"):
                    ingest.process_pdf_range(str(path),2,3,fulltext_dir=root)


    def test_explicit_reranker_configuration_reports_missing_extra(self):
        import sys
        with patch.object(ingest.rc,"CROSS_ENCODER_ENABLED",True), patch.object(ingest.rc.Resources,"_cross_encoder",None), patch.dict(sys.modules,{"sentence_transformers":None}):
            with self.assertRaisesRegex(RuntimeError,"requirements-rerank"):
                ingest.rc.Resources.cross_encoder()
