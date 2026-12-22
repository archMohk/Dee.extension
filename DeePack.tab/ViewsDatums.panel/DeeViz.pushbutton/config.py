# -*- coding: utf-8 -*-
"""
DeeViz options (SHIFT+Click) - which 3D view to open, mesh quality and
whether linked models come in. pyRevit runs a bundle's config.py instead
of script.py on Shift+Click. The quality and links choices are
remembered and used by a plain click too.
"""
import io
import json
import os

from pyrevit import forms

import dee_branding
import deew_settings
import dee_telemetry
import dee_viz_service as viz
import dee_viz_revit as sync
import dee_3d_export_service as core

# the DeeViz window talks back to this engine, so it has to stay
__persistentengine__ = True

dee_telemetry.check_access("DeeViz")

_XAML_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui.xaml")


class DeeVizOptions(dee_branding.DeeBrandedWindow):
    def __init__(self, xaml_file, views, current):
        dee_branding.DeeBrandedWindow.__init__(self, xaml_file)
        self.views = views
        self.chosen = None
        self.wants_import = False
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

    def import_click(self, sender, args):
        self.wants_import = True
        self.Close()


def import_file(doc, uidoc):
    """Issues and comments saved by a DeeViz window that could not reach
    Revit (an exported page, or another PC), written into this model."""
    path = forms.pick_file(file_ext="json", title="DeeViz file for Revit")
    if not path:
        return
    try:
        with io.open(path, "r", encoding="utf-8-sig") as source:
            items = json.loads(source.read()).get("revit") or []
    except Exception as err:
        forms.alert(u"That file could not be read:\n\n{0}".format(err), title="DeeViz")
        return
    if not items:
        forms.alert("That file holds no issues or comments for Revit. In DeeViz use "
                    "Save file for Revit.", title="DeeViz")
        return
    try:
        result = sync.apply_items(doc, items, uidoc)
    except Exception as err:
        forms.alert(u"Nothing was written:\n\n{0}".format(err), title="DeeViz")
        return
    forms.alert(sync.describe_result(result), title="DeeViz")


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
    if window.wants_import:
        import_file(doc, uidoc)
    elif window.chosen is not None:
        viz.run_with_ui(doc, window.chosen, window.settings)


main()
