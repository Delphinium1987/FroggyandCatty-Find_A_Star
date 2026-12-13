"""Optional HTTP preview. index.html also works without this server."""
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote,urlsplit
from functools import partial
import os,webbrowser
ROOT=Path(__file__).resolve().parent
class Files(SimpleHTTPRequestHandler):
    def send_head(self):
        path=unquote(urlsplit(self.path).path)
        part=path.lstrip('/')or'index.html'
        if '/'in part or '\\'in part or ':'in part or part.startswith('.')or not (ROOT/part).resolve().is_relative_to(ROOT)or not (ROOT/part).is_file():
            self.send_error(404)
            return
        return super().send_head()
    def end_headers(self):
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','no-referrer')
        super().end_headers()
if __name__=='__main__':
    with ThreadingHTTPServer(('127.0.0.1',8766),partial(Files,directory=str(ROOT)))as server:
        print('http://127.0.0.1:8766/',flush=True)
        if os.environ.get('CODESPACES')!='true':webbrowser.open('http://127.0.0.1:8766/')
        try:server.serve_forever()
        except KeyboardInterrupt:pass
