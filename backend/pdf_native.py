"""Small isolated PDFium reader. Each process owns every document and page handle."""
import json
import re
import sys

def mupdf_page(path, index):
    import pymupdf
    with pymupdf.open(path) as doc:
        page = doc[index]
        text = page.get_text("text", sort=True)
        # Empty paint logs certify a blank page. Treat annotations and unknown
        # content conservatively, including images with no embedded characters.
        blank = not text.strip() and not page.get_bboxlog() and page.first_annot is None and page.first_widget is None
        return text, blank


def read_pages(path, start, end, engine="pdfium"):
    if engine == "pymupdf":
        return mupdf_page(path, start)
    import pypdfium2 as pdfium
    result = []
    with pdfium.PdfDocument(path) as pdf:
        for index in range(start, end):
            page = pdf[index]
            try:
                text = page.get_textpage()
                try:
                    value = text.get_text_range()
                    # PDFium returns stream order for some untagged PDFs. A jump
                    # upward within the same left margin warrants a sorted fallback.
                    previous = None
                    if page.get_rotation() == 0 and len(value) == text.count_chars():
                        for match in re.finditer(r"(?m)^[^\S\r\n]*([^\s])", value):
                            left, bottom, _, top = text.get_charbox(match.start(1))
                            if previous:
                                x, y = previous
                                if abs(left - x) < 8 and bottom > y + max(8, top - bottom):
                                    value = ""
                                    break
                            previous = left, bottom
                    result.append(value.strip())
                finally:
                    text.close()
            finally:
                page.close()
    return result

if __name__ == "__main__":
    for request in sys.stdin:
        try:
            reply = {"pages":read_pages(*json.loads(request))}
        except Exception as exc:
            reply = {"error":type(exc).__name__}
        print(json.dumps(reply), flush=True)
