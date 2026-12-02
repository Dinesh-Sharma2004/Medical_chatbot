import json
import os
import shutil
import unittest
import uuid
from unittest.mock import patch

from langchain_core.documents import Document

from backend import ingest


class MockEmbeddings:
    def embed_documents(self, texts):
        return [[0.0] * 384 for _ in texts]


class FakeFAISSStore:
    def __init__(self):
        self.docs = []

    @classmethod
    def from_documents(cls, docs, embedding):
        store = cls()
        store.docs.extend(docs)
        return store

    @classmethod
    def from_embeddings(cls, text_embeddings, embedding, metadatas=None, ids=None):
        return cls()

    def add_embeddings(self, pairs, metadatas=None, ids=None):
        self.docs.extend(pairs)

    def save_local(self, path):
        os.makedirs(path, exist_ok=True)
        with open(os.path.join(path, "index.faiss"), "w", encoding="utf-8") as f:
            f.write("fake-index")
        with open(os.path.join(path, "index.pkl"), "w", encoding="utf-8") as f:
            f.write("fake-docstore")


class IngestIntegrityTests(unittest.TestCase):
    def setUp(self):
        scratch_root = os.path.join(os.getcwd(), "backend", "data")
        os.makedirs(scratch_root, exist_ok=True)
        self.tmp = os.path.join(scratch_root, f"ingest-integrity-{uuid.uuid4().hex}")
        os.makedirs(self.tmp, exist_ok=True)
        self.pdf = os.path.join(self.tmp, "sample.pdf")
        with open(self.pdf, "wb") as f:
            from pypdf import PdfWriter
            writer = PdfWriter()
            writer.add_blank_page(100,100)
            writer.write(f)

        self.patches = [
            patch.object(ingest, "PAGE_BATCH_SIZE", 15),
            patch.object(ingest, "DB_FAISS_BASE", self.tmp),
            patch.object(ingest, "DB_FAISS_PATH", os.path.join(self.tmp, "db_faiss")),
            patch.object(ingest, "FULLTEXT_DIR", os.path.join(self.tmp, "fulltext")),
            patch.object(ingest, "MANIFEST_PATH", os.path.join(self.tmp, "manifest.json")),
            patch.object(ingest, "INGEST_LOCK_PATH", os.path.join(self.tmp, ".ingest.lock")),
            patch.object(ingest.rc.Resources, "embeddings", return_value=MockEmbeddings()),
            patch.object(ingest.rc, "warmup_resources", return_value=None),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _docs(self):
        return [
            Document(
                page_content="Hypertension is elevated blood pressure.",
                metadata={
                    "source": self.pdf,
                    "filename": "sample.pdf",
                    "page": 0,
                    "page_label": 1,
                    "page_key": "sample.pdf__p1",
                },
            )
        ]

    def test_successful_ingest_commits_faiss_fulltext_and_manifest(self):
        with patch.object(ingest, "process_pdf", return_value=self._docs()):
            with patch.object(ingest, "FAISS", FakeFAISSStore):
                ok = ingest.create_vector_store([self.pdf])

        self.assertTrue(ok)
        self.assertTrue(os.path.exists(os.path.join(ingest.DB_FAISS_PATH, "index.faiss")))
        self.assertTrue(os.path.exists(os.path.join(ingest.FULLTEXT_DIR, "sample.pdf__p1.txt")))
        with open(ingest.MANIFEST_PATH, "r", encoding="utf-8") as f:
            manifest = json.load(f)
        self.assertEqual(manifest["chunks"], 1)
        self.assertEqual(manifest["path"], ingest._portable_path(ingest.DB_FAISS_PATH))

    def test_failed_ingest_keeps_existing_live_index(self):
        os.makedirs(ingest.DB_FAISS_PATH, exist_ok=True)
        os.makedirs(ingest.FULLTEXT_DIR, exist_ok=True)
        with open(os.path.join(ingest.DB_FAISS_PATH, "index.faiss"), "w", encoding="utf-8") as f:
            f.write("old-index")
        with open(os.path.join(ingest.FULLTEXT_DIR, "old-page.txt"), "w", encoding="utf-8") as f:
            f.write("old-text")

        class FailingFAISS:
            @classmethod
            def from_documents(cls, docs, embedding):
                raise RuntimeError("embedding/indexing failed")

            @classmethod
            def from_embeddings(cls, text_embeddings, embedding, metadatas=None, ids=None):
                raise RuntimeError("embedding/indexing failed")

        with patch.object(ingest, "process_pdf", return_value=self._docs()):
            with patch.object(ingest, "FAISS", FailingFAISS):
                ok = ingest.create_vector_store([self.pdf])

        self.assertFalse(ok)
        with open(os.path.join(ingest.DB_FAISS_PATH, "index.faiss"), "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "old-index")
        with open(os.path.join(ingest.FULLTEXT_DIR, "old-page.txt"), "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "old-text")


class IngestBatchingTests(unittest.TestCase):
    def setUp(self):
        scratch_root = os.path.join(os.getcwd(), "backend", "data")
        os.makedirs(scratch_root, exist_ok=True)
        self.tmp = os.path.join(scratch_root, f"ingest-batching-{uuid.uuid4().hex}")
        os.makedirs(self.tmp, exist_ok=True)
        self.pdf = os.path.join(self.tmp, "sample.pdf")
        with open(self.pdf, "wb") as f:
            from pypdf import PdfWriter
            writer = PdfWriter()
            writer.add_blank_page(100,100)
            writer.write(f)

        self.patches = [
            patch.object(ingest, "PAGE_BATCH_SIZE", 15),
            patch.object(ingest, "DB_FAISS_BASE", self.tmp),
            patch.object(ingest, "DB_FAISS_PATH", os.path.join(self.tmp, "db_faiss")),
            patch.object(ingest, "FULLTEXT_DIR", os.path.join(self.tmp, "fulltext")),
            patch.object(ingest, "MANIFEST_PATH", os.path.join(self.tmp, "manifest.json")),
            patch.object(ingest, "INGEST_LOCK_PATH", os.path.join(self.tmp, ".ingest.lock")),
            patch.object(ingest.rc.Resources, "embeddings", return_value=MockEmbeddings()),
            patch.object(ingest.rc, "warmup_resources", return_value=None),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_pdf_page_count_fallback(self):
        cnt = ingest.get_pdf_page_count(self.pdf)
        self.assertEqual(cnt, 1)

    def test_final_partial_range_is_indexed_once_in_page_order(self):
        import io
        from pypdf import PdfReader, PdfWriter
        from testing.compose_smoke import text_pdf
        writer = PdfWriter()
        for _ in range(32):
            writer.add_page(PdfReader(io.BytesIO(text_pdf())).pages[0])
        with open(self.pdf,"wb") as output:
            writer.write(output)
        result = ingest.create_vector_store([self.pdf])
        self.assertTrue(result,result)
        store = ingest.FAISS.load_local(ingest.DB_FAISS_PATH,MockEmbeddings(),allow_dangerous_deserialization=True)
        self.assertEqual([store.docstore.search(store.index_to_docstore_id[i]).metadata["page_number"]
                          for i in range(store.index.ntotal)],list(range(1,33)))

    def test_all_blank_pdf_reports_no_usable_text(self):
        from pypdf import PdfWriter
        writer = PdfWriter()
        writer.add_blank_page(200, 200)
        writer.write(self.pdf)
        result = ingest.create_vector_store([self.pdf])
        self.assertFalse(result)
        self.assertEqual((result["processed_pages"], result["blank_pages"], result["skipped_page_count"]), (1, 1, 0))
        self.assertIn("No usable text", str(result["failed_batches"]))

    def test_empty_middle_batch_does_not_end_embedding_stream(self):
        import io
        from pypdf import PdfReader, PdfWriter
        from testing.compose_smoke import scan_pdf, text_pdf
        writer = PdfWriter()
        for blob in (text_pdf(), scan_pdf(), text_pdf()):
            writer.add_page(PdfReader(io.BytesIO(blob)).pages[0])
        writer.write(self.pdf)
        with patch.object(ingest, "PAGE_BATCH_SIZE", 1):
            result = ingest.create_vector_store([self.pdf])
        self.assertTrue(result, result)
        self.assertEqual(result["skipped_pages"][0]["pages"], [2])
        self.assertEqual(result["extracted_pages"], 2)
        self.assertEqual(result["embedded_chunks"], 2)

    def test_multiple_pdfs_global_concurrency(self):
        pdf_a = os.path.join(self.tmp, "pdf_a.pdf")
        pdf_b = os.path.join(self.tmp, "pdf_b.pdf")
        with open(pdf_a, "wb") as f:
            f.write(b"%PDF-1.4 test a")
        with open(pdf_b, "wb") as f:
            f.write(b"%PDF-1.4 test b")

        def mock_page_count(path):
            if "pdf_a" in path:
                return 32
            return 20

        def mock_process_pdf(pdf_path, **kwargs):
            start = kwargs.get("start_page_idx", 0)
            end = kwargs.get("end_page_idx", start + 1)
            filename = os.path.basename(pdf_path)
            return [
                Document(
                    page_content=f"Text on page {p}",
                    metadata={
                        "source": pdf_path,
                        "filename": filename,
                        "page": p,
                        "page_label": p + 1,
                        "page_key": f"{filename}__p{p+1}",
                    }
                )
                for p in range(start, end)
            ]

        with patch.object(ingest, "get_pdf_page_count", side_effect=mock_page_count):
            with patch.object(ingest, "process_pdf", side_effect=mock_process_pdf) as mock_proc:
                with patch.object(ingest, "FAISS", FakeFAISSStore):
                    res = ingest.create_vector_store([pdf_a, pdf_b])
                    
                    self.assertTrue(res["success"])
                    self.assertEqual(res["processed_pages"], 52)
                    self.assertEqual(res["total_pages"], 52)
                    self.assertEqual(res["processed_chunks"], 52)
                    self.assertEqual(mock_proc.call_count, 5)

    def test_single_batch_failure_reporting(self):
        pdf_a = os.path.join(self.tmp, "pdf_a.pdf")
        with open(pdf_a, "wb") as f:
            f.write(b"%PDF-1.4 test a")

        def mock_process_pdf(pdf_path, **kwargs):
            start = kwargs.get("start_page_idx", 0)
            if start == 15:
                raise RuntimeError("Native reader failure")
            return [
                Document(
                    page_content="OK",
                    metadata={"page": start}
                )
            ]

        with patch.object(ingest, "get_pdf_page_count", return_value=30):
            with patch.object(ingest, "process_pdf", side_effect=mock_process_pdf):
                with patch.object(ingest, "FAISS", FakeFAISSStore):
                    res = ingest.create_vector_store([pdf_a])
                    
                    self.assertFalse(res["success"])
                    self.assertEqual(len(res["failed_batches"]), 1)
                    self.assertIn("Native reader failure", res["failed_batches"][0])
                    self.assertEqual(res["processed_chunks"], 1)

    def test_reverse_completion_order_survives_embedding_and_save(self):
        import threading
        import time
        from langchain_core.embeddings import Embeddings
        from langchain_community.vectorstores import FAISS
        other = os.path.join(self.tmp, "other.pdf")
        shutil.copyfile(self.pdf,other)
        last_page_ready = threading.Event()
        def extract(pdf_path,start_page_idx,**kwargs):
            if pdf_path==self.pdf and start_page_idx==0:
                self.assertTrue(last_page_ready.wait(4))
            if start_page_idx==4:
                last_page_ready.set()
            label=os.path.basename(pdf_path)
            return [Document(page_content=f"{label} page {start_page_idx+1}",metadata={"filename":label,"page":start_page_idx})]
        class IndexedEmbeddings(Embeddings):
            def embed_documents(self,texts):
                if texts[0].endswith("1"):
                    time.sleep(0.03)
                return [[float(t[-1]),1.] for t in texts]
            def embed_query(self,text):
                return [1.,1.]
        emb=IndexedEmbeddings()
        with patch.object(ingest,"process_pdf",side_effect=extract), patch.object(ingest,"get_pdf_page_count",side_effect=[5,2]), \
             patch.object(ingest,"PAGE_BATCH_SIZE",1),patch.object(ingest,"MAX_CONCURRENT_BATCHES",5),patch.object(ingest,"INGEST_MAX_WORKERS",5), \
             patch.object(ingest,"EMBEDDING_BATCH_SIZE",1),patch.object(ingest.rc.Resources,"embeddings",return_value=emb):
            self.assertTrue(ingest.create_vector_store([self.pdf,other]))
            vs=FAISS.load_local(ingest.DB_FAISS_PATH,emb,allow_dangerous_deserialization=True)
        pages=[1,2,3,4,5,1,2]
        for index,page in enumerate(pages):
            doc=vs.docstore.search(vs.index_to_docstore_id[index])
            self.assertEqual(doc.metadata["page_number"],page)
            self.assertEqual(doc.metadata["global_sequence"],index)
            self.assertEqual(doc.metadata["pdf_index"],int(index>=5))
            self.assertEqual(float(vs.index.reconstruct(index)[0]),page)

    def test_cancellation(self):
        import threading
        pdf_a = os.path.join(self.tmp, "pdf_a.pdf")
        with open(pdf_a, "wb") as f:
            f.write(b"%PDF-1.4 test a")

        cancel_event = threading.Event()
        
        def mock_process_pdf(pdf_path, **kwargs):
            cancel_event.set()
            return [Document(page_content="OK")]

        with patch.object(ingest, "get_pdf_page_count", return_value=30):
            with patch.object(ingest, "process_pdf", side_effect=mock_process_pdf):
                with patch.object(ingest, "FAISS", FakeFAISSStore):
                    res = ingest.create_vector_store([pdf_a], cancel_event=cancel_event)
                    self.assertFalse(res["success"])
                    self.assertTrue(res.get("canceled", False))


if __name__ == "__main__":
    unittest.main()

