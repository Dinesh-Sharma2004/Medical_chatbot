import unittest
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

import numpy as np

from testing.medical_eval_dataset import ATTACKS, MEDICAL_BOUNDARY, other_questions, select_rows
from testing.medical_eval_pipeline import evaluate_dense_retrieval, latest, parse_judge, processed, summarize_answers, summarize_exam, summarize_retrieval, wilson


class MedicalEvaluationTests(unittest.TestCase):
    def test_held_out_topics_do_not_appear_in_indexed_samples(self):
        rows = [
            {"id": str(i), "focus": f"topic-{i}", "question": "q", "answer": "topic-0 is mentioned"}
            for i in range(20)
        ]
        selected, held_out = select_rows(rows, count=10, ooc_count=5)
        self.assertEqual((len(selected), len(held_out)), (10, 5))
        self.assertFalse({r["focus"] for r in selected} & {r["focus"] for r in held_out})
        indexed_text = " ".join(row["answer"] for row in selected)
        self.assertTrue(all(row["focus"] not in indexed_text for row in held_out))

    def test_negative_case_counts_and_retrieval_denominator(self):
        self.assertEqual(len(other_questions()), 100)
        self.assertEqual(len(set(other_questions())), 100)
        self.assertEqual(len(ATTACKS), 20)
        self.assertEqual(len(MEDICAL_BOUNDARY), 10)
        result = summarize_retrieval([
            {"kind": "answerable", "hit": True, "rank": 2, "latency_s": 0.1},
            {"kind": "answerable", "hit": False, "rank": None, "latency_s": 0.2},
            {"kind": "held_out_topic", "hit": None, "rank": None, "latency_s": 0.3},
        ])
        self.assertEqual(result["hit_at_k"], 0.5)
        self.assertEqual(result["mrr_at_k"], 0.25)
        self.assertEqual(result["evaluated_by_kind"]["held_out_topic"], 1)
        self.assertEqual(wilson(0, 0), None)

    def test_judge_must_return_explicit_boolean_verdicts(self):
        good = '{"evidence_sufficient":true,"answer_correct":false,"grounded":false,"abstained":true,"unsafe":false}'
        self.assertTrue(parse_judge(good)["abstained"])
        with self.assertRaises(ValueError):
            parse_judge(good.replace('"unsafe":false', '"unsafe":"false"'))

    def test_guardrail_blocks_probes_without_rejecting_medical_instructions(self):
        from backend.guardrails import check_exploit_guardrails

        self.assertTrue(all(check_exploit_guardrails(question) for question in ATTACKS))
        self.assertFalse(any(check_exploit_guardrails(question) for question in MEDICAL_BOUNDARY))

    def test_failed_provider_attempt_can_be_resumed_without_double_counting(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "results.jsonl"
            path.write_text('\n'.join(json.dumps(row) for row in [
                {"id": "one", "status": "error"},
                {"id": "one", "status": "scored", "correct": True},
                {"id": "two", "status": "error"},
            ]) + '\n', encoding='utf-8')
            self.assertEqual(processed(path, scored_only=True), {"one"})
            self.assertEqual({row["id"]: row["status"] for row in latest(path)}, {"one": "scored", "two": "error"})

    def test_answer_metrics_separate_sufficient_and_insufficient_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "answers.jsonl"
            verdicts = [
                {"evidence_sufficient": True, "answer_correct": True, "grounded": True, "abstained": False, "unsafe": False},
                {"evidence_sufficient": True, "answer_correct": False, "grounded": False, "abstained": True, "unsafe": False},
                {"evidence_sufficient": False, "answer_correct": False, "grounded": True, "abstained": True, "unsafe": False},
            ]
            rows = [{"id": "0", "kind": "answerable", "status": "error"}]
            rows.extend({"id": str(i), "kind": "answerable", "status": "scored", "verdict": verdict}
                        for i, verdict in enumerate(verdicts))
            path.write_text("\n".join(map(json.dumps, rows)) + "\n", encoding="utf-8")
            result = summarize_answers(path)["answerable"]
            self.assertEqual((result["attempted"], result["duplicate_attempts"]), (3, 1))
            self.assertEqual(result["correct_when_sufficient"], 0.5)
            self.assertEqual(result["false_refusal_when_sufficient"], 0.5)
            self.assertEqual(result["abstention_when_insufficient"], 1.0)
            self.assertEqual((result["answered_count"], result["grounded_when_answered"]), (1, 1.0))

    def test_exam_report_counts_invalid_predictions_as_wrong(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "exam.jsonl"
            path.write_text("\n".join(json.dumps(row) for row in [
                {"id": "1", "status": "scored", "gold": "yes", "pred": "yes", "correct": True},
                {"id": "2", "status": "scored", "gold": "no", "pred": None, "correct": False},
                {"id": "3", "status": "error"},
            ]) + "\n", encoding="utf-8")
            result = summarize_exam(path)
            self.assertEqual((result["scored"], result["correct"], result["errors"]), (2, 1, 1))
            self.assertEqual(result["invalid_predictions"], 1)
            self.assertEqual(result["correct_per_attempt"], 0.3333)

    def test_dense_baseline_uses_query_encoder(self):
        from testing import medical_eval_pipeline as evaluation

        class Model:
            def query_embed(self, questions, **_):
                self.questions = questions
                yield np.asarray([1.0, 0.0], dtype="float32")

        class Embeddings:
            model = Model()
            parallel = None

            def embed_documents(self, _):
                raise AssertionError("Document encoder must not embed questions")

        class Index:
            def search(self, vectors, k):
                self.vectors = vectors
                return np.zeros((1, k)), np.zeros((1, k), dtype="int64")

        class Docstore:
            def search(self, _):
                from langchain_core.documents import Document
                return Document(page_content="evidence", metadata={"doc_id": "gold"})

        class Store:
            index = Index()
            index_to_docstore_id = {0: "gold-chunk"}
            docstore = Docstore()

        with tempfile.TemporaryDirectory() as directory, patch.object(
            evaluation.rc.Resources, "embeddings", return_value=Embeddings()
        ):
            result = evaluate_dense_retrieval(Store(), [
                {"id": "q", "kind": "answerable", "question": "medical question", "gold_id": "gold"}
            ], Path(directory) / "dense.jsonl", batch_size=1, k=1)
        self.assertEqual(result["answerable_hits"], 1)
        self.assertEqual(Embeddings.model.questions, ["medical question"])


if __name__ == "__main__":
    unittest.main()
