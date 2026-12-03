"""Synthetic-account ingestion of the retained 276-page PDF; source stays intact."""
import json
import os
import secrets
import time
import uuid
from pathlib import Path
import httpx

source = Path(os.environ['SOURCE_PDF'])
assert source.is_file()
blob = source.read_bytes()
with httpx.Client(base_url='http://frontend:8080/api',timeout=120,trust_env=False) as client:
    def api(method,path,**kw):
        response=client.request(method,path,**kw)
        response.raise_for_status()
        return response.json()
    registration=api('POST','/auth/register',json={'email':uuid.uuid4().hex+'@example.invalid',
       'password':secrets.token_urlsafe(24),'name':'Local regression validation'})
    client.headers['Authorization']='Bearer '+registration['token']
    from pypdf import PdfReader
    pages = len(PdfReader(source).pages)
    ticket=api('POST','/storage/prepare-upload',json={'files':[{'filename':'regression-276.pdf',
        'size_bytes':len(blob),'pages':pages}]})
    start=time.monotonic()
    job=api('POST','/upload/batch',data={'reservation_id':ticket['reservation_id']},
        files={'files':('regression-276.pdf',blob,'application/pdf')})
    previous=None
    while time.monotonic()-start < 1800:
        state=api('GET','/ingest/'+job['job_id'])
        marker=(state['status'],state.get('stage'),state.get('processed_pages'))
        if marker!=previous:
            print(json.dumps({'elapsed':round(time.monotonic()-start,1),'status':state['status'],
                'stage':state.get('stage'),'processed_pages':state.get('processed_pages'),
                'ocr_attempted_pages':state.get('ocr_attempted_pages')}),flush=True)
            previous=marker
        if state['status'] in {'completed','error','canceled'}:
            print(json.dumps({'final':state['status'],'seconds':round(time.monotonic()-start,2),
                'processed_pages':state.get('processed_pages'),'ocr_attempted_pages':state.get('ocr_attempted_pages'),
                'ocr_recovered_pages':state.get('ocr_recovered_pages'),'detail':state.get('detail')}),flush=True)
            break
        time.sleep(3)
    else:
        raise TimeoutError('Regression ingestion did not terminate within 30 minutes')
    assert state['status']=='completed',state.get('detail')
