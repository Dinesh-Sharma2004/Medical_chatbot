"""Real model compatibility probe; run inside the isolated OCR image."""
import json
import resource
import time

import fitz
import numpy as np
from paddleocr import PaddleOCR

started = time.monotonic()
model = PaddleOCR(
    text_detection_model_name="PP-OCRv6_small_det",
    text_recognition_model_name="PP-OCRv6_small_rec",
    use_doc_orientation_classify=False,
    use_doc_unwarping=False,
    use_textline_orientation=False,
    engine="onnxruntime",
    device="cpu",
    cpu_threads=1,
    engine_config={"intra_op_num_threads": 1, "inter_op_num_threads": 1},
)
initialized = time.monotonic()
with fitz.open() as pdf:
    page = pdf.new_page(width=450, height=180)
    page.insert_text((30, 60), "Amoxicillin 250 mg", fontsize=20)
    page.insert_text((30, 100), "Dose: 0.5 ml twice daily", fontsize=18)
    pix = page.get_pixmap(dpi=180, alpha=False)
    image = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
    results = list(model.predict(image))
for result in results:
    print(result.json)
print(json.dumps({"initialization_seconds": initialized-started,
                  "inference_seconds": time.monotonic()-initialized,
                  "peak_rss_mib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024}))
