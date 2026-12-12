# -*- coding: utf-8 -*-
"""View to Image: the crop arithmetic, presets, PNG cropping and the preview
window, outside Revit. Runs in pyRevit's IronPython:

    powershell -ExecutionPolicy Bypass -File tools/checks/run_ironpython.ps1 tools/checks/test_view_to_image.py

Set DEE_SHOT to a .png path to also get a picture of the preview window.
"""
import io
import os
import re
import shutil
import sys
import tempfile
import types

import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")
from System import Array, Byte, Uri
from System.IO import FileMode, FileStream
from System.Windows import Int32Rect, Point, Rect, Size
from System.Windows.Markup import XamlReader
from System.Windows.Media import Brushes, DrawingVisual, Pen, PixelFormats
from System.Windows.Media.Imaging import BitmapFrame, PngBitmapEncoder, RenderTargetBitmap

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MODULES = os.path.join(ROOT, "DeePack.tab", "Lazy.panel", "DeeLazy.pushbutton", "modules")


# ---- stand-ins for pyRevit ------------------------------------------------
class _Window(object):
    def __init__(self, xaml_file):
        text = io.open(xaml_file, encoding="utf-8").read()
        text = re.sub(r'\s(Click|Checked|TextChanged|SelectionChanged|SizeChanged|Mouse\w+)="\w+"', "", text)
        self.window = XamlReader.Parse(text)
        for name in re.findall(r'x:Name="(\w+)"', text):
            setattr(self, name, self.window.FindName(name))

    def Close(self):
        pass


STORE = {}
branding = types.ModuleType("dee_branding")
branding.DeeBrandedWindow = _Window
settings = types.ModuleType("deew_settings")
settings.load = lambda name, default=None: STORE.get(name, default)
settings.save = lambda name, data: STORE.__setitem__(name, data)
package = types.ModuleType("modules")
package.__path__ = [MODULES]                      # skip the real __init__ (needs Revit)
sys.modules.update({"dee_branding": branding, "deew_settings": settings, "modules": package})

from modules import dee_view_to_image_crop as crop
from modules import dee_view_to_image_preview as preview

FAILED = []


def check(name, ok):
    print("{0}  {1}".format("ok  " if ok else "FAIL", name))
    if not ok:
        FAILED.append(name)


def close(a, b):
    return all(abs(p - q) < 1e-6 for p, q in zip(a, b))


# ---- arithmetic -----------------------------------------------------------
box = (0.2, 0.2, 0.8, 0.8)
check("clean repairs rubbish", crop.clean("nonsense") == crop.FULL)
check("clean keeps a minimum size", crop.clean((0.9, 0.9, 0.1, 0.1))[2] > 0.9)
check("trims round trip", close(crop.from_trims(*crop.trims(box)), box))
check("trims that leave nothing", crop.from_trims(60, 0, 60, 0) is None)
check("negative trim refused", crop.from_trims(-1, 0, 0, 0) is None)
check("hit corner", crop.hit(box, 0.2, 0.2, 0.01, 0.01) == "lt")
check("hit edge", crop.hit(box, 0.8, 0.5, 0.01, 0.01) == "r")
check("hit inside / outside", crop.hit(box, 0.5, 0.5, 0.01, 0.01) == "move" and
      crop.hit(box, 0.05, 0.5, 0.01, 0.01) == "new")
check("move stops at the picture edge",
      close(crop.drag("move", box, (0.5, 0.5), (2.0, 0.5)), (0.4, 0.2, 1.0, 0.8)))
check("edge drag cannot cross", crop.drag("l", box, (0.2, 0.5), (0.95, 0.5))[0] < 0.8)
check("new box from any direction",
      close(crop.drag("new", crop.FULL, (0.9, 0.8), (0.1, -0.5)), (0.1, 0.0, 0.9, 0.8)))
check("a click makes no box", crop.drag("new", box, (0.5, 0.5), (0.5, 0.5)) == box)
check("pixels", crop.pixel_rect(box, 1000, 500) == (200, 100, 600, 300))
check("pixels stay inside", crop.pixel_rect((0.99, 0.99, 1.0, 1.0), 10, 10) == (9, 9, 1, 1))

presets = crop.Presets({"presets": {"Mine": [0, 0, 0.5, 1]}})
check("own preset after built-ins", presets.names()[-1] == "Mine" and presets.names()[0] == "No crop")
check("empty name refused", presets.save("  ", box, crop.RECT) is not None)
check("built-in name refused", presets.save("no CROP", box, crop.RECT) is not None)
check("saved and found again",
      presets.save("Plan", (0.1, 0.2, 0.7, 0.8), crop.CIRCLE) is None and
      crop.Presets(presets.data()).name_of((0.1, 0.2, 0.7, 0.8), crop.CIRCLE) == "Plan")
check("an old list preset is a rectangle", presets.get("Mine")[1] == crop.RECT)
check("delete", presets.delete("Plan") and not presets.delete("No crop"))

# ---- circle ---------------------------------------------------------------
W, H = 2000, 1000
check("circle is centred and round", crop.pixel_square(crop.FULL, W, H) == (500, 0, 1000, 1000))
drawn = crop.circle_drag("new", crop.FULL, (0.5, 0.5), (0.6, 0.5), W, H)
check("drawn from the centre", close(crop.circle_of(drawn, W, H), (1000, 500, 200)))
check("circle edge / inside / outside",
      crop.circle_hit(drawn, 0.6, 0.5, W, H, 5) == "size" and
      crop.circle_hit(drawn, 0.5, 0.5, W, H, 5) == "move" and
      crop.circle_hit(drawn, 0.9, 0.9, W, H, 5) == "new")
check("circle cannot grow past the picture",
      close(crop.circle_of(crop.circle_drag("size", drawn, (0, 0), (3, 3), W, H), W, H), (1000, 500, 500)))
check("moved circle stops at the edge",
      close(crop.circle_of(crop.circle_drag("move", drawn, (0.5, 0.5), (9, 0.5), W, H), W, H),
            (1800, 500, 200)))

# ---- files and window -----------------------------------------------------
temp = tempfile.mkdtemp(prefix="dee_v2i_test_")


def picture(name, w, h):
    """A sheet-like test picture."""
    visual = DrawingVisual()
    dc = visual.RenderOpen()
    dc.DrawRectangle(Brushes.White, None, Rect(0, 0, w, h))
    pen = Pen(Brushes.Black, 4)
    dc.DrawRectangle(None, pen, Rect(20, 20, w - 40, h - 40))
    dc.DrawRectangle(None, pen, Rect(w * 0.82, 20, w * 0.18 - 20, h - 40))
    dc.DrawRectangle(Brushes.SteelBlue, pen, Rect(w * 0.15, h * 0.2, w * 0.45, h * 0.5))
    dc.Close()
    target = RenderTargetBitmap(w, h, 96, 96, PixelFormats.Pbgra32)
    target.Render(visual)
    path = os.path.join(temp, name)
    save(target, path)
    return path


def save(bitmap, path):
    encoder = PngBitmapEncoder()
    encoder.Frames.Add(BitmapFrame.Create(bitmap))
    stream = FileStream(path, FileMode.Create)
    encoder.Save(stream)
    stream.Close()


def size_of(path):
    frame = preview._frame(path)
    return (frame.PixelWidth, frame.PixelHeight)


class _Mouse(object):
    Handled = False

    def __init__(self, x, y):
        self.point = Point(x, y)

    def GetPosition(self, _element):
        return self.point


try:
    wide = picture("wide.png", 2000, 1400)
    tall = picture("tall.png", 900, 1300)
    window = preview.PreviewWindow([("A101 - Plan", wide), ("Section 1", tall)], 200.0)
    root = window.window.Content
    root.Measure(Size(1100, 700))
    root.Arrange(Rect(0, 0, 1100, 700))
    root.UpdateLayout()
    window.stage_size_changed(None, None)
    check("starts uncropped", window.box == crop.FULL and window.preset_cb.SelectedItem == "No crop")

    left, top, w, h = window._picture_area()
    window.stage_down(None, _Mouse(left + 0.1 * w, top + 0.1 * h))
    window.stage_move(None, _Mouse(left + 0.7 * w, top + 0.9 * h))
    window.stage_up(None, None)
    check("drag draws a box", close(window.box, (0.1, 0.1, 0.7, 0.9)))
    check("typed fields follow", window.left_tb.Text == "10" and window.right_tb.Text == "30")
    check("shown as custom", window.preset_cb.SelectedItem == preview._CUSTOM)

    window.right_tb.Text = "40"
    window.trim_changed(None, None)
    check("typing moves the box", close(window.box, (0.1, 0.1, 0.6, 0.9)))

    window.name_tb.Text = "Plan only"
    window.save_click(None, None)
    check("preset saved to settings", "Plan only" in STORE[preview._SETTINGS]["presets"])
    window.reset_click(None, None)
    window.preset_cb.SelectedItem = "Plan only"
    window.preset_changed(None, None)
    check("preset applies", close(window.box, (0.1, 0.1, 0.6, 0.9)) and window.delete_b.IsEnabled)

    window.next_click(None, None)
    check("same crop on the next picture",
          window.index_tb.Text == "2 / 2" and close(window.box, (0.1, 0.1, 0.6, 0.9)))
    window.prev_click(None, None)

    shot = os.environ.get("DEE_SHOT")
    if shot:
        root.Background = Brushes.White
        root.Measure(Size(1100, 700))
        root.Arrange(Rect(0, 0, 1100, 700))
        root.UpdateLayout()
        target = RenderTargetBitmap(1120, 720, 96, 96, PixelFormats.Pbgra32)
        target.Render(root)
        save(target, shot)

    window.insert_click(None, None)
    check("insert remembers the crop", window.action == "insert" and
          close(STORE[preview._SETTINGS]["last"], (0.1, 0.1, 0.6, 0.9)))
    check("next time starts with it",
          close(preview.PreviewWindow([("x", wide)], 200.0).box, (0.1, 0.1, 0.6, 0.9)))

    window.circle_rb.IsChecked = True
    window.shape_changed(None, None)
    window.reset_click(None, None)
    check("circle on an uncut picture", window.size_info_tb.Text.startswith("1400 x 1400 px"))
    left, top, w, h = window._picture_area()
    window.stage_down(None, _Mouse(left + 0.375 * w, top + 0.45 * h))
    window.stage_move(None, _Mouse(left + 0.375 * w, top + 0.75 * h))
    window.stage_up(None, None)
    check("drag draws a circle", window.size_info_tb.Text.startswith("840 x 840 px"))
    window.name_tb.Text = "Detail bubble"
    window.save_click(None, None)
    window.preset_cb.SelectedItem = "No crop"
    window.preset_changed(None, None)
    check("rectangle preset leaves circle mode", window.shape == crop.RECT and window.rect_rb.IsChecked)
    window.preset_cb.SelectedItem = "Detail bubble"
    window.preset_changed(None, None)
    check("circle preset comes back round", window.shape == crop.CIRCLE and window.circle_rb.IsChecked)

    if os.environ.get("DEE_SHOT"):
        root.UpdateLayout()
        target = RenderTargetBitmap(1120, 720, 96, 96, PixelFormats.Pbgra32)
        target.Render(root)
        save(target, os.environ["DEE_SHOT"].replace(".png", "_circle.png"))

    round_file = picture("round.png", 2000, 1400)
    preview.crop_file(round_file, window.box, crop.CIRCLE)
    pixels = preview._frame(round_file)

    def alpha(x, y):
        buffer = Array.CreateInstance(Byte, 4)
        pixels.CopyPixels(Int32Rect(x, y, 1, 1), buffer, 4, 0)
        return buffer[3]

    check("circle file is square", size_of(round_file) == (840, 840))
    check("corners transparent, centre solid", alpha(2, 2) == 0 and alpha(420, 420) == 255)
    if os.environ.get("DEE_SHOT"):
        shutil.copy(round_file, os.environ["DEE_SHOT"].replace(".png", "_file.png"))
    window.rect_rb.IsChecked = True
    window.shape_changed(None, None)
    window.box = (0.1, 0.1, 0.6, 0.9)

    preview.crop_file(wide, window.box)
    preview.crop_file(tall, window.box)
    check("files cropped", size_of(wide) == (1000, 1120) and size_of(tall) == (450, 1040))
    preview.crop_file(tall, crop.FULL)
    check("no crop leaves the file", size_of(tall) == (450, 1040))
finally:
    shutil.rmtree(temp, ignore_errors=True)

print("{0} failed".format(len(FAILED)))
if FAILED:
    sys.exit(1)
