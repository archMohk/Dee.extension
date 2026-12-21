# -*- coding: utf-8 -*-
"""
DeeViz options (SHIFT+Click) - which 3D view to open, mesh quality and
whether linked models come in. pyRevit runs a bundle's config.py instead
of script.py on Shift+Click. The quality and links choices are
remembered and used by a plain click too.
"""
import os

from pyrevit import forms

import dee_branding
import deew_settings
import dee_telemetry
import dee_viz_service as viz
import dee_3d_export_service as core

dee_telemetry.check_access("DeeViz")

_XAML_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui.xaml")


class DeeVizOptions(dee_branding.DeeBrandedWindow):
    def __init__(self, xaml_file, views, current):
        dee_branding.DeeBrandedWindow.__init__(self, xaml_file)
        self.views = views
        self.chosen = None
        for view in views:
            self.view_cb.Items.Add(core.view_label(view))
        names = [core.element_name(v) for v in views]
        wanted = core.element_name(current) if current is not None else None
        self.view_cb.SelectedIndex = names.index(wanted) if wanted in names else 0
        for label, _detail, _lod, _ceiling in viz.QUALITY:
            self.quality_cb.Items.Add(label)
        self.settings = deew_settings.load(viz.SETTINGS_NAME, viz.DEFAULTS)
        self.quality_cb.SelectedIndex = max(0, min(len(viz.QUALITY) - 1,
                                                   int(self.settings.get("quality", 0))))
        self.links_cb.IsChecked = bool(self.settings.get("include_links", True))
        self.data_cb.IsChecked = bool(self.settings.get("include_data", True))
        self.views_cb.IsChecked = bool(self.settings.get("include_views", True))
        self.cad_cb.IsChecked = bool(self.settings.get("include_cad", False))

    def open_click(self, sender, args):
        self.settings = {"quality": max(0, self.quality_cb.SelectedIndex),
                         "include_links": self.links_cb.IsChecked is True,
                         "include_data": self.data_cb.IsChecked is True,
                         "include_views": self.views_cb.IsChecked is True,
                         "include_cad": self.cad_cb.IsChecked is True}
        try:
            deew_settings.save(viz.SETTINGS_NAME, self.settings)
        except Exception:
            pass
        self.chosen = self.views[max(0, self.view_cb.SelectedIndex)]
        self.Close()

    def cancel_click(self, sender, args):
        self.Close()


def main():
    uidoc = __revit__.ActiveUIDocument
    doc = uidoc.Document if uidoc else None
    if doc is None or doc.IsFamilyDocument:
        forms.alert("Open a Revit project first.", title="DeeViz")
        return
    views = core.list_3d_views(doc)
    if not views:
        forms.alert("This model has no 3D view yet.", title="DeeViz")
        return
    current = viz.pick_view(doc, uidoc.ActiveView, __revit__.Application.Username)
    window = DeeVizOptions(_XAML_FILE, views, current)
    window.ShowDialog()
    if window.chosen is not None:
        viz.run_with_ui(doc, window.chosen, window.settings)


main()
