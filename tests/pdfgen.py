"""Write small PDFs by hand, so the tests control every link, rotation, and outline entry.

Coordinates in a page spec are in the page's own (unrotated) space with the
origin at the top left, in points; the writer flips them to PDF's bottom-left
origin. Only what the tests need is supported.
"""


def _esc(text):
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def build(pages, outline=(), named=None, width=600, height=800):
    """Return PDF bytes.

    pages: list of dicts with optional keys
        text:   [(x, y, size, string)]           baseline at y from the top
        boxes:  [(x0, y0, x1, y1)]               filled black rectangles
        links:  [((x0, y0, x1, y1), target)]     target: ("page", n, y) | ("uri", url)
                                                         | ("named", name) | ("remote", file)
        rotate: 0, 90, 180, 270
        size:   (width, height) when it differs from the others
    outline: [(level, title, page or (page, y))] with levels starting at 1
    named:   {name: (page, y)} named destinations
    """
    objs = {}                                   # number -> body bytes

    def add(body, num=None):
        num = num or len(objs) + 1
        objs[num] = body if isinstance(body, bytes) else body.encode("latin-1")
        return num

    catalog, tree, font = 1, 2, 3
    objs[catalog] = objs[tree] = b""            # filled in below
    add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>", font)
    page_nums = [len(objs) + 1 + 2 * i for i in range(len(pages))]   # page, then its content

    def dest(n, y):
        return f"[{page_nums[n - 1]} 0 R /XYZ 0 {height - y} 0]"

    pending = []                                # annotations are numbered after all pages
    for i, spec in enumerate(pages):
        ops, (_, tall) = [], spec.get("size", (width, height))
        for x0, y0, x1, y1 in spec.get("boxes", ()):
            ops.append(f"0 g {x0} {tall - y1} {x1 - x0} {y1 - y0} re f")
        for x, y, size, string in spec.get("text", ()):
            ops.append(f"BT /F1 {size} Tf {x} {tall - y} Td ({_esc(string)}) Tj ET")
        stream = "\n".join(ops).encode("latin-1")
        pending.append((i, spec))
        add("", page_nums[i])                   # placeholder, needs annotation numbers
        add(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream", page_nums[i] + 1)

    for i, spec in pending:
        annots, (wide, tall) = [], spec.get("size", (width, height))
        for (x0, y0, x1, y1), target in spec.get("links", ()):
            rect = f"[{x0} {tall - y1} {x1} {tall - y0}]"
            if target[0] == "page":
                action = f"/Dest {dest(target[1], target[2])}"
            elif target[0] == "named":
                action = f"/Dest /{target[1]}"
            elif target[0] == "remote":
                action = f"/A << /S /GoToR /F ({_esc(target[1])}) /D [0 /Fit] >>"
            else:
                action = f"/A << /S /URI /URI ({_esc(target[1])}) >>"
            annots.append(add(f"<< /Type /Annot /Subtype /Link /Rect {rect} /Border [0 0 0] {action} >>"))
        refs = " ".join(f"{a} 0 R" for a in annots)
        add(f"<< /Type /Page /Parent {tree} 0 R /MediaBox [0 0 {wide} {tall}] /Rotate {spec.get('rotate', 0)} "
            f"/Resources << /Font << /F1 {font} 0 R >> >> /Contents {page_nums[i] + 1} 0 R /Annots [{refs}] >>",
            page_nums[i])

    extra = ""
    if outline:
        root = len(objs) + 1
        nums = [root + 1 + k for k in range(len(outline))]
        parent, children, stack = {}, {root: []}, [(0, root)]
        for num, (level, _title, _page) in zip(nums, outline, strict=True):
            while stack[-1][0] >= level:
                stack.pop()
            parent[num] = stack[-1][1]
            children.setdefault(parent[num], []).append(num)
            children[num] = []
            stack.append((level, num))
        add(f"<< /Type /Outlines /First {children[root][0]} 0 R /Last {children[root][-1]} 0 R "
            f"/Count {len(outline)} >>", root)
        for num, (_level, title, page) in zip(nums, outline, strict=True):
            sibs = children[parent[num]]
            k = sibs.index(num)
            target = dest(*page) if isinstance(page, tuple) else dest(page, 0)
            body = f"<< /Title ({_esc(title)}) /Parent {parent[num]} 0 R /Dest {target}"
            if k > 0:
                body += f" /Prev {sibs[k - 1]} 0 R"
            if k < len(sibs) - 1:
                body += f" /Next {sibs[k + 1]} 0 R"
            if children[num]:
                body += f" /First {children[num][0]} 0 R /Last {children[num][-1]} 0 R /Count {len(children[num])}"
            add(body + " >>", num)
        extra += f" /Outlines {root} 0 R"
    if named:
        entries = " ".join(f"/{name} {dest(page, y)}" for name, (page, y) in named.items())
        extra += f" /Dests << {entries} >>"

    kids = " ".join(f"{n} 0 R" for n in page_nums)
    add(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>", tree)
    add(f"<< /Type /Catalog /Pages {tree} 0 R{extra} >>", catalog)

    out = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    offsets = {}
    for num in sorted(objs):
        offsets[num] = len(out)
        out += b"%d 0 obj\n" % num + objs[num] + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for num in sorted(objs):
        out += b"%010d 00000 n \n" % offsets[num]
    out += b"trailer\n<< /Size %d /Root %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, catalog, xref)
    return bytes(out)
