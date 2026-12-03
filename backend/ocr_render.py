"""Bounded rendering in a separate process; never imports the OCR model."""
import os
import time
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from multiprocessing import get_context


def initialize():
    import cv2
    import fitz
    import numpy
    cv2.setNumThreads(1)


@lru_cache(maxsize=1)
def pool():
    return ProcessPoolExecutor(max_workers=1,mp_context=get_context("spawn"),initializer=initialize)


def ready():
    return True


def render_page(path, number, attempt=0):
    import cv2
    import fitz
    import numpy as np
    started = time.monotonic()
    with fitz.open(path) as pdf:
        if not 1 <= number <= len(pdf):
            raise ValueError("Page number outside PDF")
        page = pdf[number-1]
        loaded = time.monotonic()
        dpi = int(os.getenv("OCR_RENDER_DPI","180"))*(1.35 if attempt else 1)
        scale = min(dpi/72,(int(os.getenv("OCR_MAX_PIXELS","12000000"))/max(1,page.rect.width*page.rect.height))**0.5)
        pix = page.get_pixmap(matrix=fitz.Matrix(scale,scale),alpha=False,colorspace=fitz.csRGB)
        image = np.frombuffer(pix.samples,dtype=np.uint8).reshape(pix.height,pix.width,3).copy()
        rotation = page.rotation
        del pix
    # PDF image caches otherwise accumulate decoded scans across unrelated range tasks.
    fitz.TOOLS.store_shrink(100)
    rendered = time.monotonic()
    if rotation:
        image = np.ascontiguousarray(np.rot90(image,rotation//90))
    if attempt:
        gray = cv2.cvtColor(image,cv2.COLOR_RGB2GRAY)
        gray = cv2.bilateralFilter(gray,3,12,12)
        gray = cv2.createCLAHE(clipLimit=1.5,tileGridSize=(8,8)).apply(gray)
        edges = cv2.Canny(gray,80,180)
        segments = cv2.HoughLinesP(edges,1,np.pi/180,80,minLineLength=80,maxLineGap=10)
        angles = [] if segments is None else [np.degrees(np.arctan2(y2-y1,x2-x1)) for x1,y1,x2,y2 in segments[:,0]]
        angles = [a for a in angles if abs(a)<8]
        if angles and abs(float(np.median(angles)))>0.3:
            gray = cv2.warpAffine(gray,cv2.getRotationMatrix2D((gray.shape[1]/2,gray.shape[0]/2),float(np.median(angles)),1),
                                 (gray.shape[1],gray.shape[0]),borderValue=255)
        image = cv2.cvtColor(gray,cv2.COLOR_GRAY2RGB)
    return image,dict(pdf_loading_ms=(loaded-started)*1000,render_ms=(rendered-loaded)*1000,preprocessing_ms=(time.monotonic()-rendered)*1000,
                     render_dpi=round(scale*72),pixels=int(image.shape[0]*image.shape[1]))
