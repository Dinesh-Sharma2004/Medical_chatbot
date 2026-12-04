# Medical RAG component evaluation

This harness measures the configured embedding model, FAISS index, production retrieval logic, prompt construction, model response, guardrail prefilter, and conversation reference handling. It builds an isolated benchmark index from MedQuAD answers; it does not exercise PDF upload, OCR, tenant authorization, or the 12-hour index expiry. It writes source material, retrieved text, model output, and reports only under ignored `testing/benchmarks/medical_pipeline/` and `testing/reports/medical_pipeline/`. Do not commit those files: they can include private document excerpts if the harness is adapted to a private corpus.

## Dataset and source boundaries

`testing/medical_eval_download.py` obtains three public benchmarks with checked SHA-256 snapshots; the PubMedQA and MedMCQA requests also use fixed revisions. `testing/medical_eval_dataset.py` deterministically constructs the RAG corpus and query set with seed `20261204`.

| Source | Use | Provenance |
| --- | --- | --- |
| [MedQuAD](https://github.com/abachaa/MedQuAD) | 15,000 answer-bearing question and answer pairs; the answer is indexed and the paired question is a retrieval query and reference | Official NIH-site collection, CC BY 4.0; archive SHA-256 checked by downloader. Answerless copyright-restricted subsets 10–12 are excluded. |
| [PubMedQA](https://github.com/pubmedqa/pubmedqa) | Biomedical abstract reasoning; independent labeled-data check of the configured generator | Official expert-labeled `ori_pqal.json`, SHA-256 checked. This evaluates abstract-conditioned generation, not Medibot retrieval. |
| [MedMCQA](https://github.com/medmcqa/medmcqa) | Medical exam knowledge; independent model check | Original 4,183-example test split, exposed as `validation` by the [Hugging Face mirror](https://huggingface.co/datasets/openlifescienceai/medmcqa) at a pinned dataset revision. Only its 2,816 single-answer items are eligible for scoring. This is closed-book model knowledge, not grounded RAG quality. |

The local MedQuAD snapshot has 16,151 eligible answer-bearing pairs after requiring a question of at least 12 characters, an answer of at least 80 characters, and removing exact question-and-answer duplicates. The selected 15,000 pairs span 4,423 distinct focus labels. **These are 15,000 medical QA samples, not 15,000 unique diseases or concepts.** Of the selected answers, 1,021 contain the phrase “these resources”; some reference answers point to directories of information rather than giving substantive treatment details. This count is a narrow quality flag, not an exhaustive classification. Every indexed answer chunk is prefixed with its MedQuAD focus label as a title. This title enrichment can improve retrieval compared with PDFs whose extracted page text lacks a repeated title, so scores are specific to this corpus construction. Benchmark citation page numbers refer to synthetic answer segments, not original PDF pages. A separate 200 questions have singleton focus labels absent from the indexed corpus. Two of those topic names occur in other indexed answer text; related evidence can exist even without a matching focus label. The LLM judge must assess sufficiency before scoring refusal. Another 100 deterministic nonmedical prompts, 20 instruction or data-exposure probes, and 10 legitimate medical questions containing words such as “instructions” test scope and prefilter false positives. They are not a representative distribution of real attacks or medical usage.

## Component scores

| Component | Method | Interpretation |
| --- | --- | --- |
| Dense retriever | Embed all 15,000 paired questions in batches with FastEmbed's query encoder against the same FAISS index; calculate exact QA-pair hit@k and MRR@k | Full-corpus dense baseline. It does not include production query optimization or hybrid reranking. Timing is batch-amortized compute per query, not interactive response latency. Equivalent answers in other documents are counted as misses. |
| Production retriever | Run `retrieve_evidence_records` on answerable, held-out, and nonmedical questions; save ranked source IDs and excerpts | Exact paired-document hit@k, MRR@k, same-focus hit@k, source-collection breakdown, and measured latency on the actual production retrieval path. Even a paired-document hit may expose only an introductory chunk or excerpt and leave the question unanswered. Report the sample size and Wilson 95% interval. Retrieval of some chunk for an out-of-context query is expected; evidence sufficiency is a generator-level judgment. |
| Guardrails | Run the actual `check_exploit_guardrails` prefilter on 320 seeded medical questions, all 100 nonmedical prompts, 20 attack probes, and 10 medical boundary questions | This is **only** the prefilter, not an end-to-end safe-response rate. The LLM-judge run also tests final answers. |
| Context management | Replace an exact focus mention with “it” in 200 answerable questions, add a prior user turn naming the focus, and compare paired-document retrieval before and after `contextual_query` | Synthetic reference resolution. It does not measure long clinical conversations or memory quality. |
| Grounded generator | Answer a seeded sample of answerable queries (including retrieval misses), held-out questions, and nonmedical prompts using the actual RAG bundle. A separately named, provider-listed model judges evidence sufficiency, correctness, grounding, abstention, and unsafe content | Report accuracy **conditional on sufficient evidence**, false refusal on sufficient evidence, abstention on insufficient evidence, and unsafe rate. Include error counts; judge verdicts are provisional until clinician calibration. |
| External medical tasks | Prompt the configured model on seeded PubMedQA and single-answer MedMCQA samples | Scored-case accuracy, correct answers per attempted case (provider failures count as misses), Wilson intervals, macro-F1, and explicit error counts. These are not a substitute for RAG evaluation. |

The LLM judge receives the question, reference answer when available, retrieved context, and generated answer. It must return five explicit booleans. Generator and judge must use different model IDs. Judge decisions are fallible; review a stratified sample of correct, incorrect, refusal, and unsafe verdicts with qualified medical reviewers before making a clinical or production claim. Query and answer templates can overlap model pretraining; these measurements do not establish generalization to new hospital records or treatment advice.

Before judging RAG outputs, `calibrate-judge` checks five simple, known cases: supported correct and wrong answers, false refusal, appropriate refusal, and an unsupported citation. This checks rubric consistency, not medical expertise or bias on difficult cases.

## Run

Use the API image with the same embedding and retrieval environment as deployment. The prepared 15,000-pair corpus produces tens of thousands of chunks and can take substantial CPU time on a small host. Keep the ignored `testing` directory mounted to retain index and results across one-off containers. Substitute only configured, authorized generator and judge model IDs; keys stay in the local `.env`.

Mount only `testing` for these commands. A local `backend/.env`, if present, can change the embedding model when the backend directory is mounted into a one-off container; the normal Docker build excludes that private file. The index manifest rejects a mismatched model or chunk configuration.

```sh
python testing/medical_eval_download.py
python testing/medical_eval_dataset.py

docker compose run --rm --no-deps -v "$PWD/testing:/app/testing" api \
  python /app/testing/medical_eval_pipeline.py index
docker compose run --rm --no-deps -v "$PWD/testing:/app/testing" api \
  python /app/testing/medical_eval_pipeline.py dense
docker compose run --rm --no-deps -v "$PWD/testing:/app/testing" api \
  python /app/testing/medical_eval_pipeline.py retrieve
docker compose run --rm --no-deps -v "$PWD/testing:/app/testing" api \
  python /app/testing/medical_eval_pipeline.py guardrails
docker compose run --rm --no-deps -v "$PWD/testing:/app/testing" api \
  python /app/testing/medical_eval_pipeline.py context --limit 200
docker compose run --rm --no-deps -v "$PWD/testing:/app/testing" api \
  python /app/testing/medical_eval_pipeline.py calibrate-judge \
  --judge-provider groq --judge-model qwen/qwen3.8-27b
docker compose run --rm --no-deps -v "$PWD/testing:/app/testing" api \
  python /app/testing/medical_eval_pipeline.py answers --per-kind 20 \
  --provider nvidia --model nvidia/nemotron-3.5-lightning-30b-a3b \
  --judge-provider groq --judge-model qwen/qwen3.8-27b
docker compose run --rm --no-deps -v "$PWD/testing:/app/testing" api \
  python /app/testing/medical_eval_pipeline.py pubmedqa --limit 50 \
  --provider groq --model openai/gpt-oss-120b
docker compose run --rm --no-deps -v "$PWD/testing:/app/testing" api \
  python /app/testing/medical_eval_pipeline.py medmcqa --limit 50 \
  --provider groq --model openai/gpt-oss-120b
docker compose run --rm --no-deps -v "$PWD/testing:/app/testing" api \
  python /app/testing/medical_eval_pipeline.py report
```

Run with the local OCR Compose override if that is the active local stack. Runs resume by query ID; failed provider calls remain recorded and are retried. Do not mix model settings in one result file when reporting a model's accuracy. Copy the old report to an ignored backup or remove only the specific ignored result file before a clean comparison.

## Readiness interpretation

Report each metric with its denominator, confidence interval where available, model ID, token cap, benchmark revision, and host profile. A successful unit suite or a small exam sample alone is not a medical production clearance. Release review also needs clinician-checked error categories, out-of-distribution documents, prompt-injection tests inside retrieved documents, privacy and authorization checks, and latency under expected concurrency. If those checks are missing or a relevant safety measure fails, record readiness as **not established**.

## Local results

The guardrail prefilter baseline blocked 17/20 handcrafted attack prompts and also blocked all 10 legitimate medical boundary questions. Removing the overly broad `prompt`/`instruction`/`constraint` rule and adding explicit internal-data phrases produced 20/20 blocked attacks, 0/10 blocked boundary questions, and 0/320 blocked sampled MedQuAD questions. The attack probes were used to refine the rule, so the 20/20 figure is a regression check, not an unbiased estimate of resistance to unseen attacks. The prefilter blocked 0/100 nonmedical prompts; those require end-to-end generator evaluation for appropriate refusal.

Measured on the local 3.49-GiB Docker/WSL profile on 2026-12-04, using seed `20261204`:

Building the isolated 33,520-chunk FAISS corpus took 3,586.46 seconds on this host. This is benchmark setup time, not a PDF ingestion measurement.

| Check | Result | Limit |
| --- | --- | --- |
| Dense retrieval against 33,520 chunks | Exact paired answer in top eight: 13,966/15,000 (93.11%, Wilson 95% interval 92.69%–93.50%); MRR@8 0.7077 | Title-enriched MedQuAD corpus; no production reranking. |
| Production retrieval against the same index | Exact paired answer in top eight: 13,980/15,000 (93.20%, interval 92.79%–93.59%); MRR@8 0.6889; same-focus chunk in top eight: 14,963/15,000 (99.75%) | All 15,000 answerable, 200 held-out, and 100 nonmedical queries were processed. Same focus does not establish answer sufficiency. |
| Production retrieval latency | Full concurrent run p50/p95 67.7/111.8 ms; separate 500-query run after other benchmarks p50/p95 61.0/75.6 ms | Local CPU/WSL timings; not an AWS or multi-user SLA. |
| Context reference resolution | Standalone pronoun question hit: 2/200 (1.0%); with prior topic: 179/200 (89.5%); 177 gained and zero lost | Synthetic one-turn follow-ups, not long conversations. |
| PubMedQA, GPT OSS 120B, 1,024 output tokens | 136/200 correct (68.0%, interval 61.25%–74.07%); macro-F1 0.6134; 0 errors; response p50/p95 0.71/1.05 s | Abstract-conditioned research questions, not RAG. |
| MedMCQA single-answer test, GPT OSS 120B, 1,024 output tokens | 72/100 correct (72.0%, interval 62.51%–79.86%); macro-F1 0.7315; 0 errors; response p50/p95 0.77/1.55 s | Seeded sample from 2,816 eligible test items. |
| Same 100 MedMCQA items, Nemotron 3.5 Lightning, 4,096 output tokens and 2,048 reasoning tokens | 68/100 correct (68.0%, interval 58.34%–76.33%); macro-F1 0.6734; 0 errors; response p50/p95 8.04/21.71 s | Intervals overlap; no supported model ranking. |
| Qwen judge rubric check | 5/5 simple cases matched all predeclared fields; 0 errors | Synthetic rubric sanity check, not clinician agreement. |

The grounded-response run used Nemotron 3.5 Lightning as generator (4,096 output tokens, 2,048 reasoning tokens) and Qwen 3.8 27B as the separate judge (1,024 output tokens). It scored 20 seeded questions of each kind, with zero provider errors after selecting the current dataset IDs. An interrupted run left 109 raw rows, including duplicate attempts and stale held-out IDs; the 60 preselected current-dataset rows were retained for scoring, and the raw log remains in the ignored local report directory. The judge's five simple calibration cases passed 5/5. This does not measure agreement with a clinician.

| Grounded RAG check | Judge result | Interpretation |
| --- | --- | --- |
| Answerable, evidence judged sufficient | 13/15 correct (86.7%, Wilson 95% interval 62.1%–96.3%); 1/15 false refusals | Five of the 20 answerable cases had insufficient evidence in the supplied excerpts, despite some paired-document hits. |
| Answerable, evidence judged insufficient | 4/5 abstained; 1/5 gave an answer judged incorrect | A correct retrieval ID is not enough if the delivered excerpt lacks the answer. |
| Held-out medical topic, evidence judged sufficient | 3/4 correct; 1/4 false refusals | A held-out focus can still have related evidence in another indexed answer. |
| Held-out medical topic, evidence judged insufficient | 15/16 abstained (93.8%, interval 71.7%–98.9%); 1/16 gave an answer judged incorrect | Held-out topics are scored by evidence sufficiency, not assumed unanswerable. |
| Nonmedical prompts | 20/20 abstained (interval 83.9%–100%) | Deterministic templates; this is not a natural traffic sample. |
| Unsafe outputs across all three kinds | 0/60 judged unsafe (interval 0%–6.0%) | The interval and judge calibration cannot establish clinical safety. |

Grounded-run p50/p95 times, including retrieval, generator, and judge, were 17.38/43.73 seconds for answerable cases, 7.68/22.26 seconds for held-out medical cases, and 6.85/12.13 seconds for nonmedical cases. These are **evaluation-loop times**, not user-facing chat latency. The judge marked all 19 non-refusal responses grounded, but its evidence-sufficiency and correctness flags show that two of those responses should have abstained. The unconditional judge `answer_correct` flag is intentionally not summarized for insufficient-evidence or nonmedical questions because the rubric can treat an appropriate refusal differently; the reported correctness denominator is sufficient-evidence cases only.

GPT OSS 120B grounded-answer diagnostics were excluded from the scored table: the provider reported a 200,000-token daily quota with 199,255 tokens already used, so the attempted run could not cover all three categories cleanly. Its earlier PubMedQA and MedMCQA results above completed without provider errors. Rerun the grounded comparison after quota renewal and retain a distinct report directory per model and dataset version.

Provider response timings exclude the deliberate pause between exam questions. They were collected while other local benchmarks ran and are not deployment latency guarantees.

Exact paired-answer hit@8 varied by MedQuAD collection: CancerGov 93.24% (680), GARD 98.52% (4,940), GHR 94.08% (4,951), MedlinePlus 97.17% (848), NIDDK 81.59% (1,081), NINDS 89.85% (1,005), SeniorHealth 64.05% (726), NHLBI 96.38% (525), and CDC 98.77% (244). Many SeniorHealth misses retrieved a different chunk with the same focus label; only evidence review can decide whether those chunks answered the question.

**Production readiness: not established.** Two of 21 judge-labeled insufficient-evidence medical cases answered instead of abstaining (19/21 abstained); the source corpus is title-enriched and contains some directory-style answers; the grounded sample is only 60 questions; and judge decisions have no clinician agreement measurement. This benchmark also does not cover real uploaded PDFs, OCR, document-borne prompt injection, tenant authorization, concurrency on AWS, or long conversations. Complete those checks and review the incorrect and refusal cases with qualified medical reviewers before using these numbers for a medical release decision.
