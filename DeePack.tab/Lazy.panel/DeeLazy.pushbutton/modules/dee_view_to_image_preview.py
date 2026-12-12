# -*- coding: utf-8 -*-
"""
The preview-and-crop window of View to Image, and the cropping of the PNG
files. No Revit calls: it is shown between the export and the insert.

It is opened after the first window has closed, and saving a preset uses a
text box in the window rather than a prompt, so there is never a dialog on top
of a dialog.
"""
import os

import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System import Uri
from System.IO import FileMode, FileStream
from System.Windows import Int32Rect
from System.Windows.Controls import Canvas, Image
from System.Windows.Input import Cursors
from System.Windows.Media import Brushes, Color, SolidColorBrush
from System.Windows.Media.Imaging import (
    BitmapCacheOption, BitmapCreateOptions, BitmapFrame, BitmapImage,
    CroppedBitmap, PngBitmapEncoder,
)
from System.Windows.Shapes import Rectangle

import dee_branding
import deew_settings
from modules import dee_view_to_image_crop as crop

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_XAML_FILE = os.path.join(_THIS_DIR, "ViewToImagePreview.xaml")
_SETTINGS = "view_to_image_crop"
_PREVIEW_PIXELS = 1600
_GRAB = 8.0                       # how close (screen units) grabs an edge
_CUSTOM = u"(custom box)"
_SHADE = SolidColorBrush(Color.FromArgb(0xA0, 0, 0, 0))
_EDGE = SolidColorBrush(Color.FromRgb(0xF2, 0x99, 0x4D))


def _frame(path):
    """The picture, fully read so the file is not left locked."""
    return BitmapFrame.Create(Uri(path), BitmapCreateOptions.IgnoreImageCache,
                              BitmapCacheOption.OnLoad)


def _thumbnail(path, pixel_width):
    image = BitmapImage()
    image.BeginInit()
    image.CacheOption = BitmapCacheOption.OnLoad
    image.CreateOptions = BitmapCreateOptions.IgnoreImageCache
    if pixel_width > _PREVIEW_PIXELS:
        image.DecodePixelWidth = _PREVIEW_PIXELS
    image.UriSource = Uri(path)
    image.EndInit()
    return image


def crop_file(path, box):
    """Cut the PNG down to `box`, in place."""
    if crop.same(box, crop.FULL):
        return
    frame = _frame(path)
    x, y, w, h = crop.pixel_rect(box, frame.PixelWidth, frame.PixelHeight)
    encoder = PngBitmapEncoder()
    encoder.Frames.Add(BitmapFrame.Create(CroppedBitmap(frame, Int32Rect(x, y, w, h))))
    stream = FileStream(path, FileMode.Create)
    try:
        encoder.Save(stream)
    finally:
        stream.Close()


class PreviewWindow(dee_branding.DeeBrandedWindow):
    """files: [(label, png path)]. After ShowDialog: `action` is 'insert',
    'back' or None (cancelled), `box` the chosen crop."""

    def __init__(self, files, width_mm, xaml_file=_XAML_FILE):
        dee_branding.DeeBrandedWindow.__init__(self, xaml_file)
        self.files = files
        self.width_mm = width_mm
        self.action = None
        self.presets = crop.Presets(deew_settings.load(_SETTINGS, {}) or {})
        self.box = self.presets.last
        self._index = 0
        self._drag = None             # (mode, box at start, start point)
        self._syncing = True
        self._image = Image()
        self._shades = [self._rect(fill=_SHADE) for _i in range(4)]
        self._outline = self._rect(stroke=_EDGE, thickness=2)
        self._handles = [self._rect(fill=_EDGE, width=9, height=9) for _i in range(8)]
        for child in [self._image] + self._shades + [self._outline] + self._handles:
            child.IsHitTestVisible = False
            self.stage.Children.Add(child)
        self.insert_b.Content = u"Insert {0} picture(s)".format(len(files))
        self._fill_presets()
        self._syncing = False
        self._show_picture(0)
        self._write_trims()

    @staticmethod
    def _rect(fill=None, stroke=None, thickness=0, width=0, height=0):
        r = Rectangle()
        r.Fill = fill
        r.Stroke = stroke
        r.StrokeThickness = thickness
        r.Width, r.Height = width, height
        return r

    # ---------------- picture ----------------
    def _show_picture(self, index):
        self._index = index % len(self.files)
        label, path = self.files[self._index]
        frame = _frame(path)
        self._size = (frame.PixelWidth, frame.PixelHeight)
        self._image.Source = _thumbnail(path, frame.PixelWidth)
        self.index_tb.Text = u"{0} / {1}".format(self._index + 1, len(self.files))
        self.name_info_tb.Text = label
        many = len(self.files) > 1
        self.prev_b.IsEnabled = self.next_b.IsEnabled = many
        self._redraw()

    def _picture_area(self):
        """(left, top, width, height) of the picture on the stage, or None."""
        sw, sh = self.stage.ActualWidth, self.stage.ActualHeight
        if sw <= 0 or sh <= 0:
            return None
        scale = min(sw / float(self._size[0]), sh / float(self._size[1]))
        w, h = self._size[0] * scale, self._size[1] * scale
        return ((sw - w) / 2.0, (sh - h) / 2.0, w, h)

    @staticmethod
    def _put(element, x, y, w=None, h=None):
        Canvas.SetLeft(element, x)
        Canvas.SetTop(element, y)
        if w is not None:
            element.Width = max(0.0, w)
            element.Height = max(0.0, h)

    def _redraw(self):
        self._write_info()
        area = self._picture_area()
        if area is None:
            return
        left, top, w, h = area
        self._put(self._image, left, top, w, h)
        x0, y0 = left + self.box[0] * w, top + self.box[1] * h
        x1, y1 = left + self.box[2] * w, top + self.box[3] * h
        above, below, before, after = self._shades
        self._put(above, left, top, w, y0 - top)
        self._put(below, left, y1, w, top + h - y1)
        self._put(before, left, y0, x0 - left, y1 - y0)
        self._put(after, x1, y0, left + w - x1, y1 - y0)
        self._put(self._outline, x0, y0, x1 - x0, y1 - y0)
        xm, ym = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        points = [(x0, y0), (xm, y0), (x1, y0), (x0, ym), (x1, ym), (x0, y1), (xm, y1), (x1, y1)]
        for handle, (x, y) in zip(self._handles, points):
            self._put(handle, x - 4.5, y - 4.5)

    def _write_info(self):
        _x, _y, w, h = crop.pixel_rect(self.box, self._size[0], self._size[1])
        self.size_info_tb.Text = u"{0} x {1} px\nOn paper: {2:g} x {3:g} mm".format(
            w, h, self.width_mm, round(self.width_mm * h / float(w), 1))

    def stage_size_changed(self, sender, args):
        self._redraw()

    def prev_click(self, sender, args):
        self._show_picture(self._index - 1)

    def next_click(self, sender, args):
        self._show_picture(self._index + 1)

    # ---------------- dragging ----------------
    def _fraction(self, args):
        area = self._picture_area()
        if area is None:
            return None, None
        p = args.GetPosition(self.stage)
        return ((p.X - area[0]) / area[2], (p.Y - area[1]) / area[3]), area

    def _mode_at(self, point, area):
        mode = crop.hit(self.box, point[0], point[1], _GRAB / area[2], _GRAB / area[3])
        # with nothing cut yet, dragging inside draws a box instead of moving
        return "new" if mode == "move" and crop.same(self.box, crop.FULL) else mode

    def stage_down(self, sender, args):
        point, area = self._fraction(args)
        if point is None:
            return
        self._drag = (self._mode_at(point, area), self.box, point)
        self.stage.CaptureMouse()
        args.Handled = True

    def stage_move(self, sender, args):
        point, area = self._fraction(args)
        if point is None:
            return
        if self._drag is None:
            self.stage.Cursor = self._cursor(self._mode_at(point, area))
            return
        mode, box, start = self._drag
        self._set_box(crop.drag(mode, box, start, point))

    def stage_up(self, sender, args):
        self._drag = None
        self.stage.ReleaseMouseCapture()

    @staticmethod
    def _cursor(mode):
        if mode == "move":
            return Cursors.SizeAll
        if mode in ("l", "r"):
            return Cursors.SizeWE
        if mode in ("t", "b"):
            return Cursors.SizeNS
        if mode in ("lt", "rb"):
            return Cursors.SizeNWSE
        if mode in ("rt", "lb"):
            return Cursors.SizeNESW
        return Cursors.Cross

    # ---------------- box, typed values, presets ----------------
    def _set_box(self, box, typed=False):
        self.box = box
        self._redraw()
        self._select_preset()
        if not typed:
            self._write_trims()

    def _trim_boxes(self):
        return (self.left_tb, self.top_tb, self.right_tb, self.bottom_tb)

    def _write_trims(self):
        self._syncing = True
        for text_box, value in zip(self._trim_boxes(), crop.trims(self.box)):
            text_box.Text = u"{0:g}".format(value)
        self._syncing = False

    def trim_changed(self, sender, args):
        if self._syncing:
            return
        try:
            values = [float((t.Text or u"0").strip().replace(u",", u".") or 0)
                      for t in self._trim_boxes()]
        except ValueError:
            return
        box = crop.from_trims(*values)
        if box is None:
            self.status_tb.Text = u"Those cuts leave nothing of the picture."
            return
        self.status_tb.Text = u""
        self._set_box(box, typed=True)

    def reset_click(self, sender, args):
        self._set_box(crop.FULL)

    def _fill_presets(self):
        self._syncing = True
        self.preset_cb.Items.Clear()
        self.preset_cb.Items.Add(_CUSTOM)
        for name in self.presets.names():
            self.preset_cb.Items.Add(name)
        self._syncing = False
        self._select_preset()

    def _select_preset(self):
        was, self._syncing = self._syncing, True
        current = self.preset_cb.SelectedItem
        # keep the shown preset when two of them hold the same box
        if not (current in self.presets.names() and crop.same(self.presets.box(current), self.box)):
            self.preset_cb.SelectedItem = self.presets.name_of(self.box) or _CUSTOM
        self.delete_b.IsEnabled = self.preset_cb.SelectedItem in self.presets.own
        self._syncing = was

    def preset_changed(self, sender, args):
        if self._syncing:
            return
        name = self.preset_cb.SelectedItem
        box = self.presets.box(name)
        if box is not None:
            if name in self.presets.own:
                self.name_tb.Text = name
            self._set_box(box)

    def save_click(self, sender, args):
        name = (self.name_tb.Text or u"").strip()
        problem = self.presets.save(name, self.box)
        if problem:
            self.status_tb.Text = problem
            return
        self._store()
        self._fill_presets()
        self.preset_cb.SelectedItem = name
        self.delete_b.IsEnabled = True
        self.status_tb.Text = u"Preset '{0}' saved.".format(name)

    def delete_click(self, sender, args):
        name = self.preset_cb.SelectedItem
        if self.presets.delete(name):
            self._store()
            self._fill_presets()
            self.status_tb.Text = u"Preset '{0}' deleted.".format(name)

    def _store(self):
        try:
            deew_settings.save(_SETTINGS, self.presets.data())
        except Exception as ex:
            self.status_tb.Text = u"Could not save presets: {0}".format(ex)

    # ---------------- leaving ----------------
    def _leave(self, action):
        self.action = action
        self.presets.last = self.box
        self._store()
        self.Close()

    def insert_click(self, sender, args):
        self._leave("insert")

    def back_click(self, sender, args):
        self._leave("back")

    def cancel_click(self, sender, args):
        self.Close()
