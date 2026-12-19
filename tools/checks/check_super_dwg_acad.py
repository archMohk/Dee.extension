# -*- coding: utf-8 -*-
"""End-to-end check of Super DWG against a real AutoCAD. Not part of the
automated tests: it starts AutoCAD's headless engine, takes a minute, and
needs Pillow for the test pictures.

    python tools/checks/check_super_dwg_acad.py [keep]

Builds drawings that look like a Revit sheet export - pictures in model space, in a
layout, inside a block (a title block, inserted twice, once scaled and rotated, with one
picture on a locked layer) and inside an xref - plus one with a cropped picture; runs
lib/dee_super_dwg on them; then opens the RESULT FROM A FOLDER THAT HOLDS NO IMAGE OR
XREF FILES and checks, picture by picture and wherever it sits, that the drawing carries
everything itself and in the right place. Pass "keep" to leave the work folder in place.
"""
import io
import json
import math
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "lib"))
import dee_super_dwg as sd  # noqa: E402

FAILS = []


def check(ok, what):
    print(("  PASS  " if ok else "  FAIL  ") + what)
    if not ok:
        FAILS.append(what)


def lisp_path(p):
    return p.replace("\\", "/")


def run_core(exe, scr, dwg=None, marker=None, timeout=180):
    """Runs one AutoCAD console script (on a blank drawing unless `dwg`).
    With `marker`, the script is finished once it has written that file: after
    a long LISP loop the console may not get to its own QUIT line, so it is
    given a few seconds and then ended (as the converter itself does)."""
    cmd = [exe] + (["/i", dwg] if dwg else []) + ["/s", scr, "/l", "en-US"]
    with open(scr + ".log", "wb") as out:
        p = subprocess.Popen(cmd, stdout=out, stderr=subprocess.STDOUT)
        t0, seen = time.time(), None
        while p.poll() is None:
            if time.time() - t0 > timeout:
                p.kill()
                raise RuntimeError("AutoCAD console timed out on " + scr)
            if marker and os.path.exists(marker):
                seen = seen or time.time()
                if time.time() - seen > 6:
                    p.kill()
                    break
            time.sleep(0.3)
    if marker and not os.path.exists(marker):
        raise RuntimeError("AutoCAD console did not finish " + scr)


def write(path, text):
    with open(path, "w") as f:
        f.write(text)


def make_pictures(work):
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (480, 200), (255, 255, 255))
    d = ImageDraw.Draw(im)
    d.rectangle([10, 10, 230, 190], fill=(200, 30, 30))
    d.ellipse([250, 20, 450, 180], fill=(20, 90, 200))
    im.save(os.path.join(work, "logo.png"))
    bd = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
    ImageDraw.Draw(bd).ellipse([20, 20, 180, 180], fill=(30, 160, 60, 255))
    bd.save(os.path.join(work, "badge.png"))
    random.seed(7)
    ph = Image.new("RGB", (1600, 1000))
    px = ph.load()
    for y in range(1000):
        for x in range(1600):
            px[x, y] = (((x * 255) // 1600 + random.randint(-25, 25)) & 255,
                        ((y * 255) // 1000 + random.randint(-25, 25)) & 255,
                        (((x + y) * 255) // 2600 + random.randint(-25, 25)) & 255)
    ph.save(os.path.join(work, "photo.jpg"), quality=90)


# (file, label, origin, width in units, rotation deg) - attached to model space by make_drawings
PLACEMENTS = [
    ("logo.png", "logo", (1000, 500), 240, 0),
    ("logo.png", "logo rotated 30", (2000, 500), 240, 30),
    ("badge.png", "transparent badge", (1000, 1000), 100, 0),
    ("photo.jpg", "photo", (3000, 500), 320, 0),
]
# The title block: pictures in block coordinates, and where the block is inserted
# (x, y, uniform scale, rotation deg). One insert is plain, one scaled and rotated.
BLOCK_PICS = [
    ("logo.png", "block logo", (0, 0), 200, 0),
    ("badge.png", "block badge (locked layer)", (300, 0), 100, 0),
]
BLOCK_INSERTS = [(0, 3000, 1.0, 0), (4000, 3000, 2.0, 30)]
PAPER_PIC = ("logo.png", "layout logo", (10, 10), 50, 0)       # in Layout1, saved with Model current
XREF_PIC = ("badge.png", "xref badge", (0, 100), 60, 0)        # inside ref.dwg
XREF_AT = (3000, 0)
EXPECT_EMBEDDED = len(PLACEMENTS) + len(BLOCK_PICS) + 1 + 1    # model + block definition + layout + xref


def make_drawings(exe, work):
    w = lisp_path(work)
    write(os.path.join(work, "ref.scr"), "\n".join([
        '(entmake \'((0 . "CIRCLE") (10 0.0 0.0 0.0) (40 . 50.0)))',
        '_.-IMAGE _A "%s/%s" %d,%d %d %d' % ((w, XREF_PIC[0]) + XREF_PIC[2] + (XREF_PIC[3], XREF_PIC[4])),
        '_.SAVEAS 2013 "%s/ref.dwg"' % w, "_.QUIT _Y"]) + "\n")
    run_core(exe, os.path.join(work, "ref.scr"))
    lisp = ['(setvar "CMDECHO" 0)', '(setvar "ATTREQ" 0)',
            '(command "_.-LAYER" "_M" "LCK" "_S" "0" "")']
    # the title block first (everything in model space goes into it)
    for name, _label, (x, y), width, rot in BLOCK_PICS:
        if "locked" in _label:
            lisp.append('(command "_.-LAYER" "_S" "LCK" "")')
        lisp.append('(command "_.-IMAGE" "_A" "%s/%s" \'(%d %d) %d %d)' % (w, name, x, y, width, rot))
        lisp.append('(command "_.-LAYER" "_S" "0" "")')
    lisp += ['(command "_.LINE" \'(0 -20) \'(400 -20) "")',
             '(command "_.-BLOCK" "TBLK" \'(0 0) "_ALL" "")']
    lisp += ['(command "_.LINE" \'(0 0) \'(5000 0) "")', '(command "_.LINE" \'(0 0) \'(0 2000) "")']
    for name, _label, (x, y), width, rot in PLACEMENTS:
        lisp.append('(command "_.-IMAGE" "_A" "%s/%s" \'(%d %d) %d %d)' % (w, name, x, y, width, rot))
    for x, y, s, rot in BLOCK_INSERTS:
        lisp.append('(command "_.-INSERT" "TBLK" \'(%d %d) %s %s %d)' % (x, y, s, s, rot))
    lisp.append('(command "_.-XREF" "_A" "%s/ref.dwg" \'(%d %d) 1 1 0)' % ((w,) + XREF_AT))
    lisp += ['(command "_.-LAYER" "_LO" "LCK" "")',
             '(setvar "CTAB" "Layout1")', '(command "_.PSPACE")',
             '(command "_.-IMAGE" "_A" "%s/%s" \'(%d %d) %d %d)' % ((w, PAPER_PIC[0]) + PAPER_PIC[2] + (PAPER_PIC[3], PAPER_PIC[4])),
             '(setvar "CTAB" "Model")',
             '(command "_.SAVEAS" "2013" "%s/main.dwg")' % w, '(command "_.QUIT" "_Y")']
    write(os.path.join(work, "make.scr"), "\n".join(lisp) + "\n")
    run_core(exe, os.path.join(work, "make.scr"))
    # the same sheet, saved while Layout1 is the active tab (Revit exports open on a layout)
    write(os.path.join(work, "lay.scr"), "\n".join([
        '(setvar "CTAB" "Layout1")', '(command "_.SAVEAS" "2013" "%s/layout_active.dwg")' % w, '(command "_.QUIT" "_Y")']) + "\n")
    run_core(exe, os.path.join(work, "lay.scr"), dwg=os.path.join(work, "main.dwg"))
    # a drawing with a cropped picture: it cannot be redrawn, so it must stay linked and be reported
    clip = ['(setvar "CMDECHO" 0)',
            '(command "_.-IMAGE" "_A" "%s/logo.png" \'(0 0) 240 0)' % w,
            '(command "_.-IMAGE" "_A" "%s/badge.png" \'(500 0) 100 0)' % w,
            # crop it to a part of the picture (the console has no IMAGECLIP): clip on, a 40 x 40 pixel window
            '(setq d (entget (entlast)) nd \'() k 0)',
            '(foreach it d (cond ((= (car it) 280) (setq nd (cons (cons 280 1) nd)))'
            ' ((= (car it) 14) (setq nd (cons (cons 14 (if (= k 0) \'(20.0 20.0) \'(60.0 60.0))) nd) k (1+ k)))'
            ' (t (setq nd (cons it nd)))))',
            '(entmod (reverse nd))',
            '(command "_.SAVEAS" "2013" "%s/clip.dwg")' % w, '(command "_.QUIT" "_Y")']
    write(os.path.join(work, "clip.scr"), "\n".join(clip) + "\n")
    run_core(exe, os.path.join(work, "clip.scr"))


VERIFY = r"""(setq dee-out "%s/verify.txt")
(defun dee-cnt (flt / ss) (if (setq ss (ssget "_X" flt)) (sslength ss) 0))
(defun dee-verify ( / f ss rec k dict c b e imgb)
  (setq f (open dee-out "w"))
  (write-line (strcat "DWG|" (getvar "DWGNAME")) f)
  (write-line (strcat "IMAGES|" (itoa (dee-cnt '((0 . "IMAGE"))))) f)
  (write-line (strcat "LINES|" (itoa (dee-cnt '((0 . "LINE") (410 . "Model"))))) f)
  (write-line (strcat "MODEL_INSERTS|" (itoa (dee-cnt '((0 . "INSERT") (410 . "Model"))))) f)
  (write-line (strcat "MODEL_IMAGES|" (itoa (dee-cnt '((0 . "IMAGE") (410 . "Model"))))) f)
  (write-line (strcat "LAYOUT_IMAGES|" (itoa (dee-cnt '((0 . "IMAGE") (410 . "Layout1"))))) f)
  (write-line (strcat "LAYOUT_SOLIDS|" (itoa (dee-cnt '((0 . "SOLID") (410 . "Layout1"))))) f)
  (setq k 0)
  (if (setq dict (dictsearch (namedobjdict) "ACAD_IMAGE_DICT")) (foreach it dict (if (= (car it) 350) (setq k (1+ k)))))
  (write-line (strcat "IMAGEDEFS|" (itoa k)) f)
  (setq k 0 rec (tblnext "BLOCK" T))
  (while rec (if (/= 0 (logand 4 (cdr (assoc 70 rec)))) (setq k (1+ k))) (setq rec (tblnext "BLOCK")))
  (write-line (strcat "XREFBLOCKS|" (itoa k)) f)
  (setq c 0 imgb 0 b (tblnext "BLOCK" T))
  (while b
    (if (and (= 0 (logand 4 (cdr (assoc 70 b)))) (not (wcmatch (cdr (assoc 2 b)) "`**")))
      (progn (setq e (cdr (assoc -2 b)))
             (while e
               (if (= (cdr (assoc 0 (entget e))) "CIRCLE") (setq c (1+ c)))
               (if (= (cdr (assoc 0 (entget e))) "IMAGE") (setq imgb (1+ imgb)))
               (setq e (entnext e)))))
    (setq b (tblnext "BLOCK")))
  (write-line (strcat "CIRCLES_IN_BLOCKS|" (itoa c)) f)
  (write-line (strcat "IMAGES_IN_BLOCKS|" (itoa imgb)) f)
  (write-line (strcat "LCK_LOCKED|" (if (/= 0 (logand 4 (cdr (assoc 70 (tblsearch "LAYER" "LCK"))))) "yes" "no")) f)
  (write-line (strcat "CTAB|" (getvar "CTAB")) f)
  (close f)
  (princ))
(dee-verify)
_.SAVEAS _DXF 8 "%s/res.dxf"
(close (open "%s/done.txt" "w"))
_.QUIT _Y
"""


def read_dxf(path):
    """(counts the LISP wrote, entities from the DXF). Each entity is
    {"type", "where" ('model' / 'paper' / the block's name), and its codes as lists of strings}."""
    info = {}
    with io.open(path, "r", encoding="cp1252") as f:
        for line in f:
            line = line.rstrip("\r\n")
            if "|" in line:
                k, v = line.split("|", 1)
                info[k] = v
    with io.open(os.path.join(os.path.dirname(path), "res.dxf"), "r", encoding="cp1252") as f:
        lines = f.read().split("\n")
    pairs = [(lines[i].strip(), lines[i + 1].strip()) for i in range(0, len(lines) - 1, 2)]
    ents, cur, section, block, i = [], None, None, None, 0
    while i < len(pairs):
        code, val = pairs[i]
        i += 1
        if code == "0":
            if cur is not None and cur["type"] != "BLOCK_HDR":
                ents.append(cur)
            cur = None
            if val == "SECTION":
                section, block = pairs[i][1], None
                i += 1
            elif val == "ENDSEC":
                section = None
            elif val == "BLOCK":
                cur = {"type": "BLOCK_HDR"}
            elif val == "ENDBLK":
                block = None
            elif section in ("ENTITIES", "BLOCKS"):
                cur = {"type": val, "section": section, "block": block}
        elif cur is not None:
            if cur["type"] == "BLOCK_HDR":
                if code == "2":
                    block = val
            else:
                cur.setdefault(code, []).append(val)
    for e in ents:
        if e["section"] == "ENTITIES":
            e["where"] = "paper" if e.get("67") == ["1"] else "model"
        else:
            e["where"] = e["block"]
    return info, ents


def solids_of(ents, where):
    """[(4 corner points A B D C, rgb)] of the solids in one place."""
    out = []
    for e in ents:
        if e["type"] == "SOLID" and e["where"] == where:
            pts = [(float(e[str(10 + k)][0]), float(e[str(20 + k)][0])) for k in range(4)]
            out.append((pts, int(e["420"][0])))
    return out


def inserts_of(ents, where, name):
    """[(x, y, scale, rotation deg)] of the inserts of block `name` in one place."""
    out = []
    for e in ents:
        if e["type"] == "INSERT" and e["where"] == where and e["2"][0] == name:
            out.append((float(e["10"][0]), float(e["20"][0]), float(e.get("41", ["1"])[0]), float(e.get("50", ["0"])[0])))
    return out


def to_world(solids, ins):
    """Block-coordinate solids placed by an insert (x, y, scale, rotation)."""
    px, py, s, rot = ins
    r = math.radians(rot)
    c, sn = math.cos(r), math.sin(r)
    return [([(px + s * (c * x - sn * y), py + s * (sn * x + c * y)) for x, y in pts], rgb) for pts, rgb in solids]


def place(origin, width, rot, ins):
    """A picture's origin, width and rotation once its block is inserted."""
    px, py, s, irot = ins
    r = math.radians(irot)
    x, y = origin
    return (px + s * (math.cos(r) * x - math.sin(r) * y), py + s * (math.sin(r) * x + math.cos(r) * y)), width * s, rot + irot


def render_back(solids, origin, width, rot_deg, size):
    """Rebuild one placed picture from the solids that fall inside it:
    ({(col, row counted from the bottom): rgb}, how many solids)."""
    W, H = size
    u_len = width / float(W)
    r = math.radians(rot_deg)
    u = (u_len * math.cos(r), u_len * math.sin(r))
    v = (-u_len * math.sin(r), u_len * math.cos(r))
    det = u[0] * v[1] - u[1] * v[0]

    def local(p):
        dx, dy = p[0] - origin[0], p[1] - origin[1]
        return ((dx * v[1] - dy * v[0]) / det, (-dx * u[1] + dy * u[0]) / det)

    grid, count = {}, 0
    for pts, rgb in solids:
        la, lc = local(pts[0]), local(pts[3])        # entmake order: A(bottom-left) B D C(top-right)
        if not (-0.01 <= la[0] <= W + 0.01 and -0.01 <= lc[0] <= W + 0.01 and
                -0.01 <= la[1] <= H + 0.01 and -0.01 <= lc[1] <= H + 0.01):
            continue
        count += 1
        col = ((rgb >> 16) & 255, (rgb >> 8) & 255, rgb & 255)
        for vv in range(int(round(la[1])), int(round(lc[1]))):
            for cc in range(int(round(la[0])), int(round(lc[0]))):
                grid[(cc, vv)] = col
    return grid, count


def compare(png, grid, count, label, name):
    W, H = png.size
    px = png.load()
    uncovered = bad = wanted_empty = filled_wrongly = covered = 0
    total_err = 0
    sum_exp = [0, 0, 0]
    sum_got = [0, 0, 0]
    for r in range(H):
        for c in range(W):
            exp = px[c, r]
            got = grid.get((c, H - 1 - r))
            if exp[3] < 128:
                wanted_empty += 1
                filled_wrongly += got is not None
                continue
            if got is None:
                uncovered += 1
                continue
            covered += 1
            err = max(abs(got[i] - exp[i]) for i in range(3))
            total_err += err
            bad += err > 4
            for i in range(3):
                sum_exp[i] += exp[i]
                sum_got[i] += got[i]
    if name == "photo.jpg":
        # Pure random noise on a gradient: simplifying must average the noise away, so a
        # per-pixel error of 20-30 is expected. What must hold: every pixel covered and the
        # picture's overall colour unchanged.
        mean = total_err / float(max(1, covered))
        drift = max(abs(sum_exp[i] - sum_got[i]) for i in range(3)) / float(max(1, covered))
        check(uncovered == 0 and mean < 40 and drift < 4,
              "%s: fully covered, overall colour drift %.2f, simplified to %d fills for %d pixels (per-pixel error %.0f is the noise it averaged out)"
              % (label, drift, count, W * H, mean))
    elif name == "badge.png":
        check(uncovered == 0 and filled_wrongly == 0 and bad == 0 and wanted_empty > 0,
              "%s: transparent corners left empty (%d px), opaque disc exact" % (label, wanted_empty))
    else:
        check(uncovered == 0 and bad == 0, "%s: all %d pixels reproduced (%d fills)" % (label, W * H, count))


def main():
    # DEE_ACAD_CORE pins one accoreconsole.exe (here and in the converter itself).
    exe = os.environ.get("DEE_ACAD_CORE") or sd.find_autocad()
    if not exe:
        print("No full AutoCAD found - nothing to check.")
        return 0
    from PIL import Image
    base = os.path.join(os.environ.get("ProgramData", "C:\\ProgramData"), "DeePack")
    if not os.path.isdir(base):
        os.makedirs(base)
    work = tempfile.mkdtemp(prefix="check_super_", dir=base)       # ASCII path: AutoCAD scripts need it
    started = time.time()
    try:
        print("work folder:", work)
        make_pictures(work)
        print("building the test drawings with AutoCAD ...")
        make_drawings(exe, work)
        main_dwg = os.path.join(work, "main.dwg")
        clip_dwg = os.path.join(work, "clip.dwg")
        check(os.path.isfile(main_dwg), "test drawing was built")
        check(os.path.isfile(clip_dwg), "cropped-picture drawing was built")
        if not (os.path.isfile(main_dwg) and os.path.isfile(clip_dwg)):
            return 1

        out_dwg = os.path.join(work, "main_super.dwg")
        out_clip = os.path.join(work, "clip_super.dwg")
        print("running Super DWG ...")
        t0 = time.time()
        lay_dwg = os.path.join(work, "layout_active.dwg")
        out_lay = os.path.join(work, "layout_active_super.dwg")
        check(os.path.isfile(lay_dwg), "the layout-active drawing was built")
        res, res_clip, res_lay = sd.run_batch([
            {"dwg": main_dwg, "out": out_dwg}, {"dwg": clip_dwg, "out": out_clip},
            {"dwg": lay_dwg, "out": out_lay}], timeout=900)
        print("  ->", json.dumps(res), " (%.1f s)" % (time.time() - t0))
        print("  ->", json.dumps(res_clip))
        print("  ->", json.dumps(res_lay))
        check(res_lay["ok"] and res_lay["embedded"] == EXPECT_EMBEDDED and res_lay["left_linked"] == 0,
              "saved on a layout tab: every picture embedded (got %s, %s left)" % (res_lay.get("embedded"), res_lay.get("left_linked")))
        check(res["ok"], "Super DWG reported success")
        check(res["embedded"] == EXPECT_EMBEDDED, "all %d pictures embedded (got %s)" % (EXPECT_EMBEDDED, res["embedded"]))
        check(res["xrefs_bound"] == 1, "the xref was bound (got %s)" % res["xrefs_bound"])
        check(res["left_linked"] == 0, "nothing left linked (got %s)" % res["left_linked"])
        check("simplified" in res["message"], "the big photo was simplified to keep the file light")
        check(res_clip["ok"] and res_clip["embedded"] == 1, "cropped-picture drawing: the whole picture was embedded (got %s)" % res_clip.get("embedded"))
        check(res_clip["left_linked"] == 1, "cropped-picture drawing: the cropped picture is reported as left linked (got %s)" % res_clip["left_linked"])
        check("clipped" in res_clip["message"], "cropped-picture drawing: the message says why")
        if not os.path.isfile(out_dwg):
            return 1

        iso = os.path.join(work, "isolated")       # a folder with NO images and NO xref file
        os.makedirs(iso)
        iso_dwg = os.path.join(iso, "result.dwg")
        shutil.copy(out_dwg, iso_dwg)
        write(os.path.join(iso, "verify.scr"), VERIFY % (lisp_path(iso), lisp_path(iso), lisp_path(iso)))
        run_core(exe, os.path.join(iso, "verify.scr"), dwg=iso_dwg, marker=os.path.join(iso, "done.txt"))
        info, ents = read_dxf(os.path.join(iso, "verify.txt"))
        print("the result, opened on its own, contains:", info, "- %d solids" % sum(1 for e in ents if e["type"] == "SOLID"))
        check(info.get("DWG", "").lower() == "result.dwg", "verified the result drawing itself")
        check(info.get("IMAGES") == "0", "no raster images remain (model space, layouts)")
        check(info.get("IMAGES_IN_BLOCKS") == "0", "no raster images remain inside blocks")
        check(info.get("IMAGEDEFS") == "0", "no image links remain")
        check(info.get("XREFBLOCKS") == "0", "no external references remain")
        check(info.get("LINES") == "2", "the original lines are still there")
        check(info.get("CIRCLES_IN_BLOCKS") == "1", "the xref's circle is now inside the drawing")
        check(info.get("MODEL_INSERTS") == str(len(BLOCK_INSERTS) + 1),
              "model space holds only the real inserts (title block x%d + the bound xref), no left-over geometry (got %s)"
              % (len(BLOCK_INSERTS), info.get("MODEL_INSERTS")))
        check(info.get("LCK_LOCKED") == "yes", "the locked layer is locked again")
        check(info.get("CTAB") == "Model", "the drawing opens on the same layout as before")
        with open(iso_dwg, "rb") as f:
            check(f.read(6) == b"AC1027", "same DWG version as the input (2013)")
        model = solids_of(ents, "model")
        check(len(model) > 0, "the pictures are drawn as solid fills (%d in model space)" % len(model))

        def picture(name):
            return Image.open(os.path.join(work, name)).convert("RGBA")

        # pictures attached to model space
        for name, label, origin, width, rot in PLACEMENTS:
            png = picture(name)
            grid, n = render_back(model, origin, width, rot, png.size)
            compare(png, grid, n, label, name)
        # pictures inside the title block: where each insert of the block puts them
        tblk = solids_of(ents, "TBLK")
        check(len(tblk) > 0, "the title block's pictures are drawn inside its definition (%d fills)" % len(tblk))
        found = inserts_of(ents, "model", "TBLK")
        check(sorted(found) == sorted((float(x), float(y), float(s), float(r)) for x, y, s, r in BLOCK_INSERTS),
              "both inserts of the title block are still there with their placement (%s)" % found)
        for ins in found:
            world = to_world(tblk, ins)
            for name, label, origin, width, rot in BLOCK_PICS:
                png = picture(name)
                o, wd, rt = place(origin, width, rot, ins)
                grid, n = render_back(world, o, wd, rt, png.size)
                compare(png, grid, n, "%s, insert at %s scale %g rotation %g" % (label, (ins[0], ins[1]), ins[2], ins[3]), name)
        # the picture in the layout
        name, label, origin, width, rot = PAPER_PIC
        png = picture(name)
        grid, n = render_back(solids_of(ents, "paper"), origin, width, rot, png.size)
        compare(png, grid, n, label + " (drawn in its own layout)", name)
        check(not any(origin[0] <= pts[0][0] <= origin[0] + width and origin[1] <= pts[0][1] <= origin[1] + width * png.size[1] / png.size[0]
                      for pts, _rgb in model), "the layout picture did not end up in model space")
        # the picture inside the xref, now inside the bound block
        name, label, origin, width, rot = XREF_PIC
        xblock = [e["2"][0] for e in ents if e["type"] == "INSERT" and e["where"] == "model" and e["2"][0] != "TBLK"]
        check(len(xblock) == 1, "the bound xref is one block in model space (%s)" % xblock)
        if xblock:
            png = picture(name)
            world = to_world(solids_of(ents, xblock[0]), (XREF_AT[0], XREF_AT[1], 1.0, 0.0))
            grid, n = render_back(world, (XREF_AT[0] + origin[0], XREF_AT[1] + origin[1]), width, rot, png.size)
            compare(png, grid, n, label, name)
        # the sheet saved on a layout tab: same result, and the drawing still opens on that tab
        iso2 = os.path.join(work, "isolated2")
        os.makedirs(iso2)
        iso2_dwg = os.path.join(iso2, "result.dwg")
        if os.path.isfile(out_lay):
            shutil.copy(out_lay, iso2_dwg)
            write(os.path.join(iso2, "verify.scr"), VERIFY % (lisp_path(iso2), lisp_path(iso2), lisp_path(iso2)))
            run_core(exe, os.path.join(iso2, "verify.scr"), dwg=iso2_dwg, marker=os.path.join(iso2, "done.txt"))
            info2, ents2 = read_dxf(os.path.join(iso2, "verify.txt"))
            check(info2.get("CTAB") == "Layout1", "saved on a layout tab: it still opens on that tab (got %s)" % info2.get("CTAB"))
            check(info2.get("IMAGES") == "0" and info2.get("IMAGES_IN_BLOCKS") == "0" and info2.get("IMAGEDEFS") == "0",
                  "saved on a layout tab: no pictures or links remain")
            check(info2.get("MODEL_INSERTS") == str(len(BLOCK_INSERTS) + 1) and info2.get("LAYOUT_SOLIDS") == info.get("LAYOUT_SOLIDS"),
                  "saved on a layout tab: model space holds only its inserts, the layout picture is in the layout")
            check(len(solids_of(ents2, "TBLK")) == len(tblk) and len(solids_of(ents2, "model")) == len(model),
                  "saved on a layout tab: the same fills as when saved on Model")
        else:
            check(False, "saved on a layout tab: no result file")
        print("\n%s  (%.0f s)" % ("ALL CHECKS PASSED" if not FAILS else "%d CHECK(S) FAILED" % len(FAILS), time.time() - started))
        return 0 if not FAILS else 1
    finally:
        if "keep" in sys.argv:
            print("kept:", work)
        else:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
