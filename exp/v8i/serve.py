"""Expose just the local review files. No directory listing, uploads, workspace access or external bind."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
from urllib.parse import urlparse
from cases import OUT

ROOT=(OUT/'delivery/web').resolve()
class Review(BaseHTTPRequestHandler):
    def do_HEAD(self):
        self.do_GET(head=True)
    def do_GET(self,head=False):
        route=urlparse(self.path).path
        if route=='/':route='/index.html'
        if route in ('/index.html','/results.json'):
            kind='application/json; charset=utf-8' if route.endswith('json') else 'text/html; charset=utf-8'
        elif re.fullmatch(r'/comparisons/[a-z0-9_]+\.mp4',route):kind='video/mp4'
        else:return self.send_error(404)
        path=(ROOT/route[1:]).resolve()
        if not path.is_relative_to(ROOT) or not path.is_file():return self.send_error(404)
        size=path.stat().st_size
        start,end=0,size-1
        rng=self.headers.get('Range')
        if rng:
            m=re.fullmatch('bytes=([0-9]+)-([0-9]*)',rng.strip())
            if not m:return self.send_error(416)
            start=int(m[1]);end=min(int(m[2]) if m[2]else size-1,size-1)
            if not 0<=start<=end<size:return self.send_error(416)
        self.send_response(206 if rng else 200)
        self.send_header('Content-Type',kind)
        self.send_header('Accept-Ranges','bytes')
        self.send_header('Content-Length',str(end-start+1))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('Content-Security-Policy',"default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'")
        if rng:self.send_header('Content-Range',f'bytes {start}-{end}/{size}')
        self.end_headers()
        if head:return
        try:
            with path.open('rb')as f:
                f.seek(start)
                remain=end-start+1
                while remain:
                    buf=f.read(min(remain,1<<18))
                    if not buf:break
                    self.wfile.write(buf)
                    remain-=len(buf)
        except (BrokenPipeError,ConnectionResetError):pass
    def log_message(self,*args):pass


if __name__=='__main__':
    ThreadingHTTPServer(('127.0.0.1',17836),Review).serve_forever()
