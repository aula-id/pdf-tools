import html
import io
import os
import re
import tempfile
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ..core import extract_graphs

_SESSIONS = {}

def _parse_pages(spec):
    if not spec:
        return None
    out = []
    for part in spec.split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-")
            out += list(range(int(a), int(b) + 1))
        elif part:
            out.append(int(part))
    return out or None

def _parse_multipart(body, boundary):
    fields, files = {}, {}
    delim = b"--" + boundary
    for part in body.split(delim):
        part = part.strip(b"\r\n")
        if not part or part == b"--":
            continue
        if b"\r\n\r\n" not in part:
            continue
        head, data = part.split(b"\r\n\r\n", 1)
        head_text = head.decode("utf-8", "replace")
        m_name = re.search(r'name="([^"]*)"', head_text)
        if not m_name:
            continue
        name = m_name.group(1)
        m_file = re.search(r'filename="([^"]*)"', head_text)
        if m_file:
            files[name] = (m_file.group(1), data)
        else:
            fields[name] = data.decode("utf-8", "replace").strip()
    return fields, files

PAGE_FORM = """<!doctype html>
<html><head><meta charset="utf-8"><title>pdfnano</title>
<style>
 body{{font-family:system-ui,sans-serif;max-width:720px;margin:40px auto;padding:0 16px;color:#1a1a1a}}
 h1{{font-size:1.6rem}} .sub{{color:#666;margin-top:-8px}}
 label{{display:block;margin:14px 0 4px;font-weight:600;font-size:.9rem}}
 input[type=text],input[type=number]{{width:100%;padding:8px;border:1px solid #ccc;border-radius:6px;box-sizing:border-box}}
 .row{{display:flex;gap:16px}} .row>div{{flex:1}}
 .check{{font-weight:400;display:flex;align-items:center;gap:6px;margin:8px 0}}
 button{{margin-top:20px;padding:10px 20px;background:#111;color:#fff;border:0;border-radius:6px;font-size:1rem;cursor:pointer}}
 .card{{background:#fafafa;border:1px solid #eee;border-radius:10px;padding:18px}}
</style></head><body>
<h1>pdfnano</h1>
<p class="sub">Extract vector plots from a datasheet PDF.</p>
<div class="card">
<form method="post" action="/extract" enctype="multipart/form-data">
 <label>PDF file</label>
 <input type="file" name="pdf" accept="application/pdf" required>
 <div class="row">
  <div><label>Pages (e.g. 3,4 or 3-6)</label><input type="text" name="pages" placeholder="all"></div>
  <div><label>Prefix</label><input type="text" name="prefix" placeholder="(none)"></div>
 </div>
 <div class="row">
  <div><label>DPI</label><input type="number" name="dpi" value="400"></div>
  <div><label>Figure-ID (auto / regex / blank=grid)</label><input type="text" name="figid" value="{figid}"></div>
 </div>
 <label class="check"><input type="checkbox" name="decrypt"> decrypt (strip permission flags)</label>
 <label class="check"><input type="checkbox" name="titles"> append title slug to filenames</label>
 <label class="check"><input type="checkbox" name="figures" checked> include vector figures/diagrams</label>
 <label class="check"><input type="checkbox" name="images" checked> include embedded images</label>
 <label class="check"><input type="checkbox" name="contact"> build contact sheet</label>
 <button type="submit">Extract</button>
</form>
</div>
</body></html>"""

def _result_page(token, records, err=None):
    if err:
        body = f'<div class="card"><b>Failed:</b> {html.escape(err)}</div>'
    elif not records:
        body = '<div class="card">Nothing found. Try widening options or a different page range.</div>'
    else:
        cards = []
        for r in records:
            name = os.path.basename(r["path"])
            src = f"/img?token={token}&name={html.escape(name)}"
            cards.append(
                f'<figure class="thumb"><a href="{src}" download>'
                f'<img src="{src}" alt="{html.escape(name)}"></a>'
                f'<figcaption>{html.escape(name)}<br><small>{r["width"]}x{r["height"]} '
                f'· p{r["page"]} · {html.escape(str(r["figid"] or ""))}</small></figcaption></figure>'
            )
        body = (f'<p>{len(records)} graph(s) extracted.</p>'
                f'<div class="grid">{"".join(cards)}</div>')
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>pdfnano results</title>
<style>
 body{{font-family:system-ui,sans-serif;max-width:980px;margin:40px auto;padding:0 16px;color:#1a1a1a}}
 a.back{{color:#06c;text-decoration:none}} h1{{font-size:1.4rem}}
 .grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:16px;margin-top:16px}}
 .thumb{{margin:0;border:1px solid #eee;border-radius:10px;padding:10px;background:#fafafa;text-align:center}}
 .thumb img{{max-width:100%;height:auto;border:1px solid #ddd;border-radius:4px}}
 figcaption{{font-size:.8rem;margin-top:6px;word-break:break-all}}
 .card{{background:#fafafa;border:1px solid #eee;border-radius:10px;padding:18px}}
</style></head><body>
<h1>pdfnano results</h1>
<p><a class="back" href="/">&larr; extract another</a></p>
{body}
</body></html>"""

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="text/html; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/" or self.path.startswith("/?"):
            self._send(200, PAGE_FORM.format(figid="auto"))
            return
        if self.path.startswith("/img"):
            self._serve_img()
            return
        self._send(404, "not found", "text/plain; charset=utf-8")

    def _serve_img(self):
        from urllib.parse import urlparse, parse_qs
        q = parse_qs(urlparse(self.path).query)
        token = (q.get("token") or [""])[0]
        name = (q.get("name") or [""])[0]
        out_dir = _SESSIONS.get(token)
        if not out_dir or name != os.path.basename(name):
            self._send(404, "not found", "text/plain; charset=utf-8")
            return
        path = os.path.join(out_dir, name)
        if not os.path.isfile(path):
            self._send(404, "not found", "text/plain; charset=utf-8")
            return
        with open(path, "rb") as f:
            data = f.read()
        self._send(200, data, "image/png")

    def do_POST(self):
        if self.path != "/extract":
            self._send(404, "not found", "text/plain; charset=utf-8")
            return
        ctype = self.headers.get("Content-Type", "")
        m = re.search(r"boundary=([^;]+)", ctype)
        if "multipart/form-data" not in ctype or not m:
            self._send(400, "expected multipart form", "text/plain; charset=utf-8")
            return
        boundary = m.group(1).strip('"').encode("utf-8")
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        fields, files = _parse_multipart(body, boundary)

        if "pdf" not in files or not files["pdf"][1]:
            self._send(200, _result_page(None, None, err="no PDF uploaded"))
            return

        token = uuid.uuid4().hex
        out_dir = os.path.join(tempfile.gettempdir(), f"pdfnano_{token}")
        os.makedirs(out_dir, exist_ok=True)

        fd, pdf_path = tempfile.mkstemp(suffix=".pdf")
        with os.fdopen(fd, "wb") as f:
            f.write(files["pdf"][1])

        figid = fields.get("figid", "auto")
        try:
            try:
                dpi = int(fields.get("dpi") or 400)
            except ValueError:
                dpi = 400
            records = extract_graphs(
                pdf_path,
                pages=_parse_pages(fields.get("pages", "")),
                out=out_dir,
                prefix=fields.get("prefix", ""),
                dpi=dpi,
                figid_pattern=figid,
                titles="titles" in fields,
                figures="figures" in fields,
                images="images" in fields,
                decrypt="decrypt" in fields,
                contact_sheet_out="contact" in fields,
                verbose=False,
            )
            _SESSIONS[token] = out_dir
            self._send(200, _result_page(token, records))
        except Exception as e:
            self._send(200, _result_page(token, None, err=str(e)))
        finally:
            if os.path.exists(pdf_path):
                os.unlink(pdf_path)

def serve(host="127.0.0.1", port=8000):
    httpd = ThreadingHTTPServer((host, port), Handler)
    url = f"http://{host}:{port}/"
    print(f"pdfnano web GUI running at {url}")
    print("Press Ctrl+C to stop.")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped.")
    finally:
        httpd.server_close()
