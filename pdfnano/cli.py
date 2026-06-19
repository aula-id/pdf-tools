import argparse
import re
import sys

from . import __version__
from .core import extract_graphs, DEFAULT_PAD, DEFAULT_SIZE

def parse_pages(spec):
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

def _add_extract_args(ap):
    ap.add_argument("pdf")
    ap.add_argument("--pages", default="", help="e.g. '3,4' or '3-6' (1-based). default: all")
    ap.add_argument("--out", default="./graphs", help="save directory")
    ap.add_argument("--prefix", default="", help="filename prefix for every image")
    ap.add_argument("--dpi", type=int, default=400)
    ap.add_argument("--pad", default=",".join(map(str, DEFAULT_PAD)),
                    help="left,right,top,bottom in PDF pt")
    ap.add_argument("--size", default=",".join(map(str, DEFAULT_SIZE)),
                    help="frame band min_w,max_w,min_h,max_h in pt")
    ap.add_argument("--col-tol", type=float, default=15)
    ap.add_argument("--row-tol", type=float, default=15)
    ap.add_argument("--no-grid-fill", action="store_true",
                    help="don't recover frames drawn as loose lines")
    ap.add_argument("--titles", action="store_true",
                    help="append best-effort title slug to filenames")
    ap.add_argument("--no-figures", action="store_true",
                    help="don't extract non-plot vector figures/diagrams (extracted by default)")
    ap.add_argument("--no-images", action="store_true",
                    help="don't extract embedded raster images (extracted by default)")
    ap.add_argument("--figid-pattern", default="auto",
                    help="per-plot figure-code regex. 'auto' (default) infers it "
                         "from the PDF; '' uses grid-position names like p3_r1c2; "
                         "or pass your own regex.")
    ap.add_argument("--decrypt", action="store_true",
                    help="strip encryption/permission flags with qpdf before reading")
    ap.add_argument("--password", default=None, help="user password, if the PDF has one")
    ap.add_argument("--contact-sheet", action="store_true")
    ap.add_argument("--debug", action="store_true",
                    help="save a per-page overlay of detected frames (red) vs all rects (blue)")

def cmd_extract(a):
    if a.figid_pattern != "auto":
        try:
            re.compile(a.figid_pattern)
        except re.error as e:
            print(f"bad --figid-pattern: {e}", file=sys.stderr)
            sys.exit(2)

    recs = extract_graphs(
        a.pdf,
        pages=parse_pages(a.pages),
        out=a.out,
        prefix=a.prefix,
        dpi=a.dpi,
        pad=tuple(int(x) for x in a.pad.split(",")),
        size=tuple(int(x) for x in a.size.split(",")),
        col_tol=a.col_tol,
        row_tol=a.row_tol,
        grid_fill=not a.no_grid_fill,
        figid_pattern=a.figid_pattern,
        titles=a.titles,
        figures=not a.no_figures,
        images=not a.no_images,
        decrypt=a.decrypt,
        password=a.password,
        contact_sheet_out=a.contact_sheet,
        debug=a.debug,
        verbose=True,
    )
    if not recs:
        print("Nothing found. Widen --size, check --pages, or try --debug to see detection.")
        sys.exit(1)

def cmd_web(a):
    from .web import serve
    serve(host=a.host, port=a.port)

def build_parser():
    ap = argparse.ArgumentParser(prog="pdfnano",
                                 description="Extract datasheet plots as PNGs.")
    ap.add_argument("--version", action="version", version=f"pdfnano {__version__}")
    sub = ap.add_subparsers(dest="command")

    ex = sub.add_parser("extract", help="extract plots from a PDF (default command)")
    _add_extract_args(ex)
    ex.set_defaults(func=cmd_extract)

    web = sub.add_parser("web", help="launch the local web GUI")
    web.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1)")
    web.add_argument("--port", type=int, default=8000, help="port (default 8000)")
    web.set_defaults(func=cmd_web)

    return ap

def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    known = {"extract", "web"}
    if argv and argv[0] not in known and not argv[0].startswith("-"):
        argv = ["extract"] + argv

    ap = build_parser()
    a = ap.parse_args(argv)
    if not getattr(a, "func", None):
        ap.print_help()
        sys.exit(1)
    a.func(a)

if __name__ == "__main__":
    main()
