"""Small isolated PDFium reader. Each process owns every document and page handle."""
import json
import sys

def read_pages(path, start, end):
    import pypdfium2 as pdfium
    result = []
    with pdfium.PdfDocument(path) as pdf:
        for index in range(start, end):
            page = pdf[index]
            try:
                text = page.get_textpage()
                try:
                    result.append(text.get_text_range().strip())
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

