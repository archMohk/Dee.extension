# -*- coding: utf-8 -*-
"""
DeeViz
Opens the current 3D view in its own real-time window, in the way a
renderer such as Enscape does: sun and soft shadows, sky, several view
styles, walk and fly, and full control of the sun's date, time and
place. If the active view is not 3D, the default 3D view opens.

In the window: click an element for its data; hide or isolate it or its
category; fix a flickering surface; and see it in the plans, sections, 3D
views and sheets that show it. A key plan at the bottom left shows where you
are, and V V opens Visibility/Graphics, laid out like Revit's own dialog.

The bar at the bottom also has perspective or ortho, measuring (length,
angle and an X Y Z laser), Coordination (clashes within this file and against
linked models), Issues (status, priority, owner, due date; HTML, CSV and BCF
reports), a material editor, pinned comments, and presets that keep the whole
set-up. Export writes screenshots, short video, or one HTML file holding the
model and the work done on it, which opens in a browser on a PC without
Revit. All of it stays in the window, its browser storage and the files you
save; nothing is written back to the model.

Shift+Click to choose the view, mesh quality and what is included (see
config.py).

All of the work lives in lib/dee_viz_service.py and the window itself is
lib/deeviz_viewer.html. The model is only read - there is no Transaction
anywhere in this tool.
"""
from pyrevit import forms

import deew_settings
import dee_telemetry
import dee_viz_service as viz

dee_telemetry.check_access("DeeViz")


def main():
    uidoc = __revit__.ActiveUIDocument
    doc = uidoc.Document if uidoc else None
    if doc is None:
        forms.alert("Open a Revit project first.", title="DeeViz")
        return
    if doc.IsFamilyDocument:
        forms.alert("DeeViz opens a project's 3D view. It cannot be run inside the "
                    "Family Editor.", title="DeeViz")
        return
    view = viz.pick_view(doc, uidoc.ActiveView, __revit__.Application.Username)
    if view is None:
        forms.alert("This model has no 3D view yet. Create one (or open the default {3D} "
                    "view) and run DeeViz again.", title="DeeViz")
        return
    viz.run_with_ui(doc, view, deew_settings.load(viz.SETTINGS_NAME, viz.DEFAULTS))


main()
