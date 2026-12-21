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

A rail on the right holds every tool, one under the other: View, Sun,
Measure (length, angle and an X Y Z laser), Section (several section boxes and
X, Y, Z cuts, or a cut into any face you click), Clashes (within this file and against linked models),
Materials, Comments, Presets, Export (screenshots, short video, or one HTML
file holding the model and the work done on it, which opens in a browser
without Revit), Issues (status, priority, owner and due date, with HTML, CSV
and BCF reports), ACC and More. The bar at the bottom is for moving about:
orbit, walk, fly, perspective or ortho, fit, and Show all.

"Update Revit" writes the issues and comments into the model, each as a 3D
view of the type "3Dee View", boxed round what it is about, with its elements
coloured, a text note and the whole record stored on the view, so the next
window reads them back. Views are never deleted - one whose issue was deleted
is renamed. ACC saves the reports into a folder of ACC Docs through Autodesk
Desktop Connector, including a BCF file that ACC can import as issues - and
creates ACC issues directly, after signing in to Autodesk in the browser. That
needs an app of your own registered at aps.autodesk.com (type "Desktop,
Mobile, and Single-Page Web App", callback http://localhost:8917/callback) and
its Client ID added by the ACC account admin under Custom Integrations.

On a phone the rail becomes tabs along the bottom and each panel a sheet that
pulls up; pinch to zoom, drag two fingers to pan, and walk or fly with the
on-screen stick.

Shift+Click to choose the view, mesh quality and what is included (see
config.py).

The work lives in lib/dee_viz_service.py, the window itself is
lib/deeviz_viewer.html, the line between the window and Revit is
lib/dee_viz_link.py, the writing is lib/dee_viz_revit.py and Autodesk's cloud
is lib/dee_viz_cloud.py. Opening DeeViz only reads the model; it is changed
when "Update Revit" is pressed, or a saved issues file is imported from
Shift+Click.
"""
from pyrevit import forms

import deew_settings
import dee_telemetry
import dee_viz_service as viz

# the DeeViz window talks back to this engine, so it has to stay
__persistentengine__ = True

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
