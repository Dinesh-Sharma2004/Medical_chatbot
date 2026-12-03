"""Persistent PaddleOCR inference; this module belongs only in the OCR image."""
import os
import re
import time
import unicodedata

_model = None
initialization_seconds = None
_stage_ms = {"detection_ms":0.0,"recognition_ms":0.0}


class TimedStage:
    """Time iterator advancement only, excluding work the consumer does between yields."""
    def __init__(self, predictor, name):
        self.predictor, self.name = predictor, name

    def __getattr__(self, name):
        return getattr(self.predictor,name)

    def __call__(self, *args, **kwargs):
        iterator = iter(self.predictor(*args,**kwargs))
        while True:
            started = time.monotonic()
            try:
                result = next(iterator)
            except StopIteration:
                return
            finally:
                _stage_ms[self.name] += (time.monotonic()-started)*1000
            yield result


def model():
    global _model, initialization_seconds
    if _model is None:
        started = time.monotonic()
        from paddleocr import PaddleOCR
        import cv2
        cv2.setNumThreads(max(1,int(os.getenv("OCR_CPU_THREADS","1"))))
        tier = os.getenv("OCR_MODEL_TIER", "small")
        if tier not in {"small", "medium", "tiny"}:
            raise ValueError("OCR_MODEL_TIER must be small, medium or tiny")
        if os.getenv("OCR_INFERENCE_BACKEND", "onnx") != "onnx":
            raise ValueError("This CPU worker requires the verified ONNX backend")
        _model = PaddleOCR(text_detection_model_name=f"PP-OCRv6_{tier}_det",
                          text_recognition_model_name=f"PP-OCRv6_{tier}_rec",
                          text_recognition_batch_size=max(1,int(os.getenv("OCR_BATCH_SIZE", os.getenv("OCR_INFERENCE_BATCH_SIZE", "4")))),
                          use_doc_orientation_classify=False, use_doc_unwarping=False,
                          use_textline_orientation=False, engine="onnxruntime", device="cpu",
                          engine_config={"intra_op_num_threads": max(1,int(os.getenv("OCR_CPU_THREADS","1"))),
                                         "inter_op_num_threads": 1},
                          cpu_threads=max(1, int(os.getenv("OCR_CPU_THREADS", "1"))))
        pipeline = _model.paddlex_pipeline._pipeline
        pipeline.text_det_model = TimedStage(pipeline.text_det_model,"detection_ms")
        pipeline.text_rec_model = TimedStage(pipeline.text_rec_model,"recognition_ms")
        initialization_seconds = time.monotonic() - started
    return _model


def reading_order(lines):
    """Separate columns across clear gutters, retaining aligned rows as tabular text.

    No numerical normalization: each cell is the exact recognition output.
    Ambiguous layouts remain row-aligned and carry a warning for source verification.
    """
    if not lines:
        return "", []
    lines = sorted(lines, key=lambda line: (line["box"][1], line["box"][0]))
    rows = []
    for line in lines:
        box = line["box"]
        center = (box[1] + box[3]) / 2
        if rows and abs(rows[-1][0] - center) < max(5, (box[3]-box[1])*0.5):
            rows[-1][1].append(line)
        else:
            rows.append((center, [line]))
    multi = [row for _, row in rows if len(row) > 1]
    # Short aligned cells are safer kept together (dosage tables) than read column-first.
    if len(multi) >= 2 and sum(len(x["text"].split()) for row in multi for x in row)/sum(map(len, multi)) < 4:
        text = "\n".join(" | ".join(x["text"] for x in sorted(row, key=lambda x:x["box"][0])) for _,row in rows)
        return text, ["Aligned cells preserved as rows; verify table relationships in the original PDF."]
    left = min(x["box"][0] for x in lines)
    right = max(x["box"][2] for x in lines)
    mid = (left+right)/2
    a = [x for x in lines if x["box"][2] < mid]
    b = [x for x in lines if x["box"][0] > mid]
    spanning = [x for x in lines if x not in a and x not in b]
    if len(a) >= 2 and len(b) >= 2 and all(x["box"][1] < min(a[0]["box"][1],b[0]["box"][1]) for x in spanning):
        return "\n".join(x["text"] for x in spanning+a+b), ["Column order inferred from bounding boxes; verify complex layouts."]
    return "\n".join("  ".join(x["text"] for x in sorted(row,key=lambda x:x["box"][0])) for _,row in rows), []


def quality(text, lines):
    warnings = []
    confidence = sum(x["confidence"]*len(x["text"]) for x in lines)/max(1,sum(len(x["text"]) for x in lines))
    visible = "".join(text.split())
    corrupt = sum(c == "\ufffd" or unicodedata.category(c) in {"Co","Cc","Cs"} for c in visible)
    useful = sum(c.isalnum() for c in visible)
    if confidence < float(os.getenv("OCR_MIN_CONFIDENCE", "0.85")):
        warnings.append("Low recognition confidence; verify against the original page.")
    if useful < int(os.getenv("OCR_MIN_TEXT_CHARS", "8")):
        warnings.append("Very little recognized text.")
    if corrupt or re.search(r"(.)\1{7,}", visible):
        warnings.append("Possible corrupt or repeated recognition output.")
    words = text.split()
    if len(words)>8 and sum(len(w)==1 for w in words)>len(words)*0.6:
        warnings.append("Fragmented recognition output.")
    if any(any(c.isdigit() for c in x["text"]) and x["confidence"] < 0.9 for x in lines):
        warnings.append("Uncertain numerical text: verify dosages, units and decimal points.")
    return useful >= 2 and corrupt/max(1,len(visible)) < 0.1, confidence, warnings


def infer_page(path, number, check, retry_notice=None, rendered=None):
    from .ocr_render import render_page, pool
    started = time.monotonic()
    timings = dict(pdf_loading_ms=0,render_ms=0,render_wait_ms=0,preprocessing_ms=0,inference_ms=0,collection_ms=0)
    engine = model()
    before_stages = dict(_stage_ms)
    attempts = []
    for attempt in range(2):
        check()
        if attempt and retry_notice:
            retry_notice()
        waiting = time.monotonic()
        if not attempt and rendered is not None:
            image, info = rendered.result(timeout=30)
        elif rendered is not None:
            image, info = pool().submit(render_page,path,number,attempt).result(timeout=30)
        else:
            image, info = render_page(path,number,attempt)
        timings["render_wait_ms"] += (time.monotonic()-waiting)*1000
        for key in ("pdf_loading_ms", "render_ms", "preprocessing_ms"):
            timings[key] += info[key]
        check()
        measured = time.monotonic()
        try:
            raw = next(iter(engine.predict(image))).json["res"]
        finally:
            del image
        timings["inference_ms"] += (time.monotonic()-measured)*1000
        measured = time.monotonic()
        lines = [{"text":text,"confidence":float(score),"box":box,"polygon":poly}
                 for text,score,box,poly in zip(raw["rec_texts"],raw["rec_scores"],raw["rec_boxes"],raw["rec_polys"])]
        text, layout_warnings = reading_order(lines)
        success, confidence, warnings = quality(text,lines)
        if len(text.strip()) < 20 and len(text.strip())/max(1,info["pixels"]) < 0.00001:
            warnings.append("Very sparse recognition; compare with the original page.")
        attempts.append(dict(text=text,success=success,confidence=confidence,warnings=warnings+layout_warnings,
                             lines=lines,render_dpi=info["render_dpi"],attempt=attempt+1))
        timings["collection_ms"] += (time.monotonic()-measured)*1000
        check()
        if success and not warnings:
            break
    best = max(attempts,key=lambda r:(r["success"],r["confidence"]))
    timings.update({k:_stage_ms[k]-before_stages[k] for k in _stage_ms})
    return dict(best,page_number=number,extraction_method="paddleocr",model_tier=os.getenv("OCR_MODEL_TIER","small"),
                outcome="low_confidence" if best["success"] and best["warnings"] else "ocr_extracted" if best["success"] else "skipped",
                attempts=attempts,timings={k:round(v,3) for k,v in timings.items()},
                processing_time_ms=round((time.monotonic()-started)*1000))
