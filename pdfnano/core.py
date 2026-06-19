import os
import re
import shutil
import subprocess
import tempfile
from collections import defaultdict

import pdfplumber
import pypdfium2 as pdfium
from PIL import Image, ImageDraw, ImageFont

DEFAULT_FIGID_PATTERN = r"^IT[R]?\d{3,}$"
DEFAULT_PAD = (44, 16, 13, 21)
DEFAULT_SIZE = (120, 260, 100, 220)

def decrypt_pdf(src, password=None):
    fd, tmp = tempfile.mkstemp(suffix=".pdf")
    os.close(fd)

    if shutil.which("qpdf"):
        cmd = ["qpdf", "--decrypt"]
        if password:
            cmd.append(f"--password={password}")
        cmd += [src, tmp]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode not in (0, 3):
            os.path.exists(tmp) and os.unlink(tmp)
            raise RuntimeError(f"qpdf --decrypt failed: {r.stderr.strip() or r.returncode}")
        return tmp

    try:
        import pikepdf
        with pikepdf.open(src, password=password or "") as pdf:
            pdf.save(tmp)
        return tmp
    except Exception as e:
        os.path.exists(tmp) and os.unlink(tmp)
        raise RuntimeError(f"decrypt needs qpdf or pikepdf installed ({e})")

def cluster_1d(values, tol):
    vals = sorted(values)
    groups, cur = [], [vals[0]]
    for v in vals[1:]:
        if v - cur[-1] <= tol:
            cur.append(v)
        else:
            groups.append(cur); cur = [v]
    groups.append(cur)
    return [round(sum(g) / len(g), 1) for g in groups]

def cell_has_content(page, box, need=4):
    x0, top, x1, bottom = box
    n = 0
    for obj in page.curves + page.lines:
        cx = (obj["x0"] + obj["x1"]) / 2
        cy = (obj["top"] + obj["bottom"]) / 2
        if x0 <= cx <= x1 and top <= cy <= bottom:
            n += 1
            if n >= need:
                return True
    return False

def detect_frames(page, size, col_tol, row_tol, grid_fill):
    min_w, max_w, min_h, max_h = size
    rects = [r for r in page.rects
             if min_w <= r["width"] <= max_w and min_h <= r["height"] <= max_h]
    if not rects:
        return []

    w = round(sorted(r["width"] for r in rects)[len(rects) // 2])
    h = round(sorted(r["height"] for r in rects)[len(rects) // 2])
    cols = cluster_1d([r["x0"] for r in rects], col_tol)
    rows = cluster_1d([r["top"] for r in rects], row_tol)
    have = {(round(r["x0"]), round(r["top"])) for r in rects}

    frames = []
    for cx in cols:
        for ry in rows:
            box = (cx, ry, cx + w, ry + h)
            near = any(abs(cx - hx) <= col_tol and abs(ry - hy) <= row_tol
                       for hx, hy in have)
            if near:
                frames.append(box)
            elif grid_fill and cell_has_content(page, box):
                frames.append(box)
    return frames

def _overlap_frac(a, b):
    ax0, at, ax1, ab = a
    bx0, bt, bx1, bb = b
    ix0 = max(ax0, bx0); iy0 = max(at, bt)
    ix1 = min(ax1, bx1); iy1 = min(ab, bb)
    inter = max(0, ix1 - ix0) * max(0, iy1 - iy0)
    area = max(1e-6, (ax1 - ax0) * (ab - at))
    return inter / area


def _overlaps_any(box, boxes, thr):
    return any(_overlap_frac(box, b) > thr for b in boxes)


def detect_images(page, min_w=40, min_h=40):
    out = []
    for im in page.images:
        x0, top, x1, bottom = im["x0"], im["top"], im["x1"], im["bottom"]
        if (x1 - x0) >= min_w and (bottom - top) >= min_h:
            out.append((round(x0, 1), round(top, 1), round(x1, 1), round(bottom, 1)))
    return out


def detect_figures(page, gap=18, min_w=60, min_h=60, min_objs=8,
                   max_frac=0.7, cell=6):
    from collections import deque
    objs = [(o["x0"], o["top"], o["x1"], o["bottom"])
            for o in (page.curves + page.lines + page.rects)]
    if not objs:
        return []

    W = max(1, int(page.width / cell) + 2)
    H = max(1, int(page.height / cell) + 2)
    grid = [[False] * W for _ in range(H)]
    for x0, t, x1, btm in objs:
        cx0 = max(0, int(x0 / cell)); cx1 = min(W - 1, int(x1 / cell))
        cy0 = max(0, int(t / cell));  cy1 = min(H - 1, int(btm / cell))
        for gy in range(cy0, cy1 + 1):
            row = grid[gy]
            for gx in range(cx0, cx1 + 1):
                row[gx] = True

    gc = max(1, int(gap / cell))
    dil = [[False] * W for _ in range(H)]
    for y in range(H):
        for x in range(W):
            if not grid[y][x]:
                continue
            for dy in range(-gc, gc + 1):
                yy = y + dy
                if 0 <= yy < H:
                    r = dil[yy]
                    for dx in range(-gc, gc + 1):
                        xx = x + dx
                        if 0 <= xx < W:
                            r[xx] = True

    seen = [[False] * W for _ in range(H)]
    page_area = max(1.0, page.width * page.height)
    boxes = []
    for y in range(H):
        for x in range(W):
            if not dil[y][x] or seen[y][x]:
                continue
            q = deque([(y, x)]); seen[y][x] = True
            comp = []
            while q:
                cy, cx = q.popleft(); comp.append((cy, cx))
                for dy in (-1, 0, 1):
                    for dx in (-1, 0, 1):
                        ny, nx = cy + dy, cx + dx
                        if 0 <= ny < H and 0 <= nx < W and dil[ny][nx] and not seen[ny][nx]:
                            seen[ny][nx] = True; q.append((ny, nx))
            ys = [c[0] for c in comp]; xs = [c[1] for c in comp]
            bx0 = min(xs) * cell; bx1 = (max(xs) + 1) * cell
            bt = min(ys) * cell;  bbtm = (max(ys) + 1) * cell
            inside = [b for b in objs
                      if not (b[2] < bx0 or b[0] > bx1 or b[3] < bt or b[1] > bbtm)]
            if len(inside) < min_objs:
                continue
            rx0 = min(b[0] for b in inside); rx1 = max(b[2] for b in inside)
            rt = min(b[1] for b in inside);  rb = max(b[3] for b in inside)
            if (rx1 - rx0) < min_w or (rb - rt) < min_h:
                continue
            if ((rx1 - rx0) * (rb - rt)) / page_area > max_frac:
                continue
            boxes.append((round(rx0, 1), round(rt, 1), round(rx1, 1), round(rb, 1)))
    return boxes

def detect_figid_pattern(plumb, idxs, size, col_tol, row_tol, grid_fill, log):
    samples = []
    for pi in idxs:
        page = plumb.pages[pi]
        frames = detect_frames(page, size, col_tol, row_tol, grid_fill)
        if not frames:
            continue
        words = page.extract_words(use_text_flow=False)
        for x0, top, x1, bottom in frames:
            best, tok = 1e9, None
            for w in words:
                t = w["text"]
                if not (3 <= len(t) <= 14):
                    continue
                if not re.match(r"^[A-Za-z][A-Za-z0-9./_-]*$", t):
                    continue
                if not (re.search(r"[A-Za-z]", t) and re.search(r"\d", t)):
                    continue
                cy = (w["top"] + w["bottom"]) / 2
                cx = (w["x0"] + w["x1"]) / 2
                if bottom - 4 <= cy <= bottom + 34 and x0 - 6 <= cx <= x1 + 60:
                    d = (cy - bottom) + abs(cx - x1)
                    if d < best:
                        best, tok = d, t
            if tok:
                samples.append(tok)

    if not samples:
        log("auto figid: no caption codes found -> grid-position names")
        return None

    if all(re.match(r"^[A-Za-z]+\d+$", t) for t in samples):
        amax = max(len(re.match(r"^([A-Za-z]+)", t).group(1)) for t in samples)
        pat = r"^[A-Za-z]{1,%d}\d{2,}$" % max(1, amax)
    else:
        pat = r"^(?=.*[A-Za-z])(?=.*\d)[A-Za-z0-9._/-]{3,}$"
    examples = ", ".join(sorted(set(samples))[:3])
    log(f"auto figid: pattern {pat} from {len(samples)} sample(s) (e.g. {examples})")
    return re.compile(pat)

def slug(text, maxlen=40):
    s = re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")
    return s[:maxlen] or ""

def grid_pos(box, col_xs, row_ys):
    x0, top = box[0], box[1]
    col = min(range(len(col_xs)), key=lambda i: abs(col_xs[i] - x0)) + 1
    row = min(range(len(row_ys)), key=lambda i: abs(row_ys[i] - top)) + 1
    return row, col

def name_for(page, box, page_no, col_xs, row_ys, figid_re, include_title):
    x0, top, x1, bottom = box
    words = page.extract_words(use_text_flow=False)
    row, col = grid_pos(box, col_xs, row_ys)

    fig = None
    if figid_re is not None:
        best = 1e9
        for w in words:
            if not figid_re.match(w["text"]):
                continue
            cy = (w["top"] + w["bottom"]) / 2
            cx = (w["x0"] + w["x1"]) / 2
            if bottom - 4 <= cy <= bottom + 34 and x0 - 6 <= cx <= x1 + 60:
                d = (cy - bottom) + abs(cx - x1)
                if d < best:
                    best, fig = d, w["text"]

    tw = [w for w in words
          if top - 15 <= (w["top"] + w["bottom"]) / 2 <= top - 2
          and x0 - 8 <= (w["x0"] + w["x1"]) / 2 <= x1 + 8
          and (figid_re is None or not figid_re.match(w["text"]))]
    tw.sort(key=lambda w: w["x0"])
    title = slug("".join(w["text"] for w in tw)) or None

    base = fig if fig else f"p{page_no}_r{row}c{col}"
    stem = f"{base}__{title}" if (include_title and title) else base
    meta = {"figid": fig, "title": title, "row": row, "col": col,
            "kind": "figid" if fig else "grid"}
    return stem, meta

def name_for_figure(page, box, page_no, idx, include_title):
    x0, top, x1, bottom = box
    base = f"p{page_no}_fig{idx}"
    title = None
    if include_title:
        words = page.extract_words(use_text_flow=False)
        band = [w for w in words
                if top - 30 <= (w["top"] + w["bottom"]) / 2 <= top - 2
                and x0 - 12 <= (w["x0"] + w["x1"]) / 2 <= x1 + 12]
        band.sort(key=lambda w: (round(w["top"]), w["x0"]))
        title = slug(" ".join(w["text"] for w in band)) or None
    stem = f"{base}__{title}" if (include_title and title) else base
    meta = {"figid": None, "title": title, "row": idx, "col": 1, "kind": "figure"}
    return stem, meta

def build_contact_sheet(items, outpath, cols=3, tw=360):
    if not items:
        return
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 15)
    except Exception:
        font = ImageFont.load_default()
    pad, capH = 14, 26
    thumbs = [(name, im.resize((tw, int(im.height * tw / im.width)))) for name, im in items]
    rowH = max(t.height for _, t in thumbs) + capH
    rows = (len(thumbs) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * tw + (cols + 1) * pad, rows * (rowH + pad) + pad), "white")
    d = ImageDraw.Draw(sheet)
    for i, (name, t) in enumerate(thumbs):
        r, c = divmod(i, cols)
        x, y = pad + c * (tw + pad), pad + r * (rowH + pad)
        sheet.paste(t, (x, y))
        d.rectangle([x, y, x + tw, y + t.height], outline=(180, 180, 180))
        d.text((x + 2, y + t.height + 5), name, fill="black", font=font)
    sheet.save(outpath)

def save_overlay(page_img, frames, page, scale, path):
    over = page_img.copy()
    d = ImageDraw.Draw(over)
    for r in page.rects:
        d.rectangle([r["x0"] * scale, r["top"] * scale, r["x1"] * scale, r["bottom"] * scale],
                    outline=(0, 120, 255), width=2)
    for (x0, top, x1, bottom) in frames:
        d.rectangle([x0 * scale, top * scale, x1 * scale, bottom * scale],
                    outline=(220, 0, 0), width=4)
    over.save(path)

def extract_graphs(pdf, *, pages=None, out="./graphs", prefix="", dpi=400,
                   pad=DEFAULT_PAD, size=DEFAULT_SIZE, col_tol=15, row_tol=15,
                   grid_fill=True, figid_pattern="auto", titles=False,
                   figures=True, images=True, decrypt=False, password=None, contact_sheet_out=False,
                   debug=False, verbose=True):
    auto_figid = (figid_pattern == "auto")
    figid_re = (re.compile(figid_pattern)
                if (figid_pattern and not auto_figid and figid_pattern.strip())
                else None)
    os.makedirs(out, exist_ok=True)
    log = print if verbose else (lambda *a, **k: None)

    work = pdf
    tmp = None
    if decrypt:
        tmp = decrypt_pdf(pdf, password)
        work = tmp
        log(f"decrypted via {'qpdf' if shutil.which('qpdf') else 'pikepdf'} -> temp copy")

    plumb = render = None
    records, thumbs = [], []
    try:
        plumb = pdfplumber.open(work)
        render = pdfium.PdfDocument(work)
        total_pages = len(plumb.pages)
        idxs = ([p - 1 for p in pages if 1 <= p <= total_pages]
                if pages else list(range(total_pages)))

        if auto_figid:
            figid_re = detect_figid_pattern(plumb, idxs, size, col_tol,
                                            row_tol, grid_fill, log)

        scale = dpi / 72.0
        padL, padR, padT, padB = pad
        for pi in idxs:
            page = plumb.pages[pi]
            plots = detect_frames(page, size, col_tol, row_tol, grid_fill)
            items = [("plot", b) for b in plots]
            figs = []
            if figures:
                figs = [b for b in detect_figures(page)
                        if not _overlaps_any(b, plots, 0.3)]
                items += [("figure", b) for b in figs]
            if images:
                taken = plots + figs
                imgs = [b for b in detect_images(page)
                        if not _overlaps_any(b, taken, 0.3)]
                items += [("image", b) for b in imgs]
            items.sort(key=lambda it: (round(it[1][1] / 20), it[1][0]))

            page_img = render[pi].render(scale=scale).to_pil().convert("RGB")
            if debug:
                dbg = os.path.join(out, f"{prefix}_debug_p{pi+1}.png")
                save_overlay(page_img, [b for _, b in items], page, scale, dbg)
                log(f"page {pi+1}: debug overlay -> {os.path.basename(dbg)}")
            if not items:
                log(f"page {pi+1}: nothing found")
                continue

            col_xs = sorted({b[0] for k, b in items if k == "plot"}) or [0]
            row_ys = sorted({b[1] for k, b in items if k == "plot"}) or [0]
            pw, ph = page_img.size
            seen = defaultdict(int)
            fig_n = img_n = 0
            for kind, box in items:
                if kind == "plot":
                    stem, meta = name_for(page, box, pi + 1, col_xs, row_ys, figid_re, titles)
                    pl, pr, pt2, pb = padL, padR, padT, padB
                elif kind == "figure":
                    fig_n += 1
                    stem, meta = name_for_figure(page, box, pi + 1, fig_n, titles)
                    pl = pr = pt2 = pb = 8
                else:
                    img_n += 1
                    stem = f"p{pi+1}_img{img_n}"
                    meta = {"figid": None, "title": None, "row": img_n, "col": 1, "kind": "image"}
                    pl = pr = pt2 = pb = 8
                seen[stem] += 1
                if seen[stem] > 1:
                    stem = f"{stem}_{seen[stem]}"
                x0, top, x1, bottom = box
                crop = page_img.crop((
                    max(0, int((x0 - pl) * scale)),
                    max(0, int((top - pt2) * scale)),
                    min(pw, int((x1 + pr) * scale)),
                    min(ph, int((bottom + pb) * scale)),
                ))
                path = os.path.join(out, f"{prefix}{stem}.png")
                crop.save(path)
                thumbs.append((f"{prefix}{stem}.png", crop))
                records.append({"path": path, "page": pi + 1, "row": meta["row"],
                                "col": meta["col"], "figid": meta["figid"],
                                "title": meta["title"], "box": box,
                                "width": crop.width, "height": crop.height})
                log(f"page {pi+1}: {os.path.basename(path):44s} {crop.width}x{crop.height}  ({meta['kind']})")
    finally:
        if plumb is not None:
            plumb.close()
        if render is not None:
            render.close()
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)

    if contact_sheet_out and thumbs:
        cs = os.path.join(out, f"{prefix}_INDEX_contact_sheet.png")
        build_contact_sheet(thumbs, cs)
        log(f"index: {cs}")

    log(f"DONE — {len(records)} graphs -> {out}")
    return records
