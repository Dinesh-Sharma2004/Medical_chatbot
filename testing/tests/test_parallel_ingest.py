"""Deterministic ranges, bounded results, numerical integrity and strict native extraction."""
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
from backend.batch_pipeline import NativeReaders, ordered_window, streamed_ordered_window
from testing.compose_smoke import text_pdf, scan_pdf


class ParallelPipelineTests(unittest.TestCase):
    def test_pages_stream_before_range_completion_but_keep_global_order(self):
        release = threading.Event()
        second_finished = threading.Event()
        def task(info):
            if info["index"] == 0:
                info["emit_page"]([0])
                self.assertTrue(release.wait(5))
                info["emit_page"]([1])
            else:
                info["emit_page"]([2])
                second_finished.set()
            return info,[],[],{}
        with ThreadPoolExecutor(2) as pool:
            results = streamed_ordered_window(pool,task,[{"index":0},{"index":1}],2,lambda:None)
            first = next(results)
            self.assertEqual(first[1],[0])
            self.assertIsNone(first[3])
            self.assertTrue(second_finished.wait(5))
            release.set()
            remaining = list(results)
        self.assertEqual([n for item in [first]+remaining for n in item[1]],[0,1,2])
        self.assertEqual(sum(item[3] is not None for item in remaining),2)

    def test_closing_stream_releases_blocked_producers(self):
        done = [threading.Event(),threading.Event()]
        def task(info):
            try:
                for n in range(20):
                    info["emit_page"]([n])
            finally:
                done[info["index"]].set()
            return info,[],[],{}
        with ThreadPoolExecutor(2) as pool:
            results = streamed_ordered_window(pool,task,[{"index":0},{"index":1}],2,lambda:None)
            next(results)
            results.close()
            self.assertTrue(all(event.wait(5) for event in done))

    def test_embedding_failure_closes_its_stream(self):
        closed=threading.Event()
        def documents():
            try:
                for i in range(100):
                    yield Document(page_content="medical text",metadata={"doc_id":str(i)})
            finally:
                closed.set()
        class InvalidModel:
            def embed_documents(self,texts):
                return [[float("nan")] for _ in texts]
        with self.assertRaises(ValueError):
            ingest._embed_documents_parallel(documents(),InvalidModel(),None,None)
        self.assertTrue(closed.is_set())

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
        second_finished = threading.Event()
        def finish_out_of_order(n):
            if n == 0:
                self.assertTrue(second_finished.wait(5))
            elif n == 1:
                second_finished.set()
            return n
        with ThreadPoolExecutor(3) as pool:
            results=ordered_window(pool,finish_out_of_order,source(),3,lambda:None)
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

    def test_mixed_pages_report_only_nonblank_unextractable_pages(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "mixed.pdf"
            writer = PdfWriter()
            for blob in [text_pdf(), None, scan_pdf(), None, scan_pdf()]:
                if blob:
                    writer.add_page(PdfReader(io.BytesIO(blob)).pages[0])
                else:
                    writer.add_blank_page(350, 200)
            writer.write(path)
            outcomes = {"blank": [], "skipped": []}
            chunks = ingest.process_pdf_range(str(path), 0, 5, fulltext_dir=root, page_outcomes=outcomes)
            self.assertEqual(outcomes, {"blank": [2, 4], "skipped": [3, 5], "reason": "No readable embedded text"})
            self.assertEqual([c.metadata["page_label"] for c in chunks], [1])

    def test_missing_poppler_is_fatal_not_a_skipped_page(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "scan.pdf"
            path.write_bytes(scan_pdf())
            with patch("backend.ingest.subprocess.run", side_effect=FileNotFoundError("pdftotext")):
                with self.assertRaises(FileNotFoundError):
                    ingest.process_pdf_range(str(path), 0, 1, fulltext_dir=root)

    def test_sorted_native_fallbacks_preserve_rotated_table_and_unicode(self):
        import pymupdf
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "selectable.pdf"
            with pymupdf.open() as pdf:
                page = pdf.new_page()
                font = pymupdf.Font("helv")
                page.insert_font(fontname="embedded", fontbuffer=font.buffer)
                for y, label, value in [(60, "1. Sodium", "140 mmol/L"), (90, "2. β", "5 µg ± 1")]:
                    page.insert_text((40, y), label, fontname="embedded")
                    page.insert_text((220, y), value, fontname="embedded")
                page.set_rotation(90)
                pdf.save(path)
            for engine in ("pymupdf", "pypdf", "pdftotext"):
                from contextlib import ExitStack
                with ExitStack() as stack:
                    stack.enter_context(patch.object(ingest, "pdfium_pdf_range", return_value=[]))
                    if engine != "pymupdf":
                        stack.enter_context(patch("backend.pdf_native.mupdf_page", return_value=("", False)))
                    if engine == "pdftotext":
                        stack.enter_context(patch("pypdf._page.PageObject.extract_text", return_value=""))
                    rows = ingest.process_pdf_range(str(path), 0, 1, fulltext_dir=root)
                    self.assertEqual(len(rows), 1)
                    self.assertEqual(rows[0].metadata["extraction_method"], engine)
                    text = rows[0].page_content
                    self.assertEqual(text.count("Sodium"), 1)
                    self.assertIn("µg", text)
                    self.assertIn("±", text)
                    self.assertIn("β", text)
                    self.assertIn("mmol/L", text)

    def test_two_columns_and_reversed_stream_order(self):
        import pymupdf
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "columns.pdf"
            with pymupdf.open() as pdf:
                page = pdf.new_page()
                page.insert_text((40, 60), "Left column opening\nLeft column conclusion")
                page.insert_text((330, 60), "Right column opening\nRight column conclusion")
                page = pdf.new_page()
                page.insert_text((40, 180), "Second numbered section")
                page.insert_text((40, 60), "First numbered section")
                pdf.save(path)
            rows = ingest.process_pdf_range(str(path), 0, 2, fulltext_dir=root)
            self.assertEqual([r.metadata["page_label"] for r in rows], [1, 2])
            columns, sections = [r.page_content for r in rows]
            self.assertLess(columns.index("Left column conclusion"), columns.index("Right column opening"))
            self.assertLess(sections.index("First numbered"), sections.index("Second numbered"))

    def test_explicit_reranker_configuration_reports_missing_extra(self):
        import sys
        with patch.object(ingest.rc,"CROSS_ENCODER_ENABLED",True), patch.object(ingest.rc.Resources,"_cross_encoder",None), patch.dict(sys.modules,{"sentence_transformers":None}):
            with self.assertRaisesRegex(RuntimeError,"requirements-rerank"):
                ingest.rc.Resources.cross_encoder()
