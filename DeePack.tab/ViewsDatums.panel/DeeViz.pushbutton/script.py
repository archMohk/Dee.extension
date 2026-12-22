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
Materials (a new colour, or a real picture from this PC), Parameter, Comments, Presets, Export (screenshots, short video, or one HTML
file holding the model and the work done on it, which opens in a browser
without Revit), Issues (status, priority, owner and due date, with HTML, CSV
and BCF reports), ACC and More. The bar at the bottom is for moving about:
orbit, walk, fly, perspective or ortho, fit, Show all, Match Revit and Send
to Revit. Match Revit turns the window to what the Revit 3D view shows now:
angle, zoom or lens, section box, and what is hidden there. Send to Revit does
the reverse, in one undoable step, with a temporary hide; a view of yours is
never switched between flat and perspective ("3Dee DeeViz View" is used).

Plan is a floor plan of any level, with the height of the cut and the depth of
view adjustable and what is cut filled black. A comment or issue made in a plan
opens in it again. Draw, on a comment or issue card, puts pen strokes, lines,
arrows, boxes and text on its saved picture, with undo and an eraser.

To get somebody's remarks: export the HTML file and send it. They open it in a
browser, add comments, issues and drawings, and press "Save file to send back".
"Load returned HTML" (Comments, Issues or Presets panel, the Export menu, or
drop the file on the window) merges theirs into yours, ready to push to Revit.

Parameter checks a list of parameters against the model: preset 1 is Dubai BIM
Parameters, then every parameter the model has, then any Excel list you load.
It works in three steps: check, add the parameters the model does not have (as
shared parameters, by category), then fill. Filling goes category by category;
for what is empty it offers likely values marked Sure, Likely or Assumption,
takes typed ones, or steps through them one by one (Next missing) with the
element zoomed in. Values wait until you press Write to Revit. "Excel to fill
in" sends the empty ones out and loads them back. The 3D view colours itself,
by the one parameter you have open; Share has the Revit "3Dee Parameter View"
(rooms as a plan per level), the Excel report (the Dynamo check's two sheets)
and a HTML report. It checks this model's own elements, not those of links.

Issues and Comments each have their own "Push to Revit": every issue becomes a
3D view of the type "3Dee Issue View", every comment one of the type "3Dee
Comment View", boxed round what it is about, with its elements coloured, a text
note and the whole record stored on the view, so the next window reads them
back. Deleting one in DeeViz deletes its view. Revit cannot show a picture in a
3D view, so one that was drawn on also gets a drafting view ("3Dee Issue
Picture" or "3Dee Comment Picture") with the picture and its text; "Picture in
Revit" on the card opens it.

ACC saves the reports into a folder of ACC Docs through Autodesk Desktop
Connector, including a BCF file that ACC can import as issues - and
creates ACC issues directly. It uses the Autodesk sign-in of the other Dee ACC
tools (acc_config.json, DeeAccount), so there is nothing extra to set up.

On a phone the rail becomes tabs along the bottom and each panel a sheet that
pulls up; pinch to zoom, drag two fingers to pan, and walk or fly with the
on-screen stick.

Shift+Click to choose the view, mesh quality and what is included (see
config.py).

The work lives in lib/dee_viz_service.py, the window itself is
lib/deeviz_viewer.html, the line between the window and Revit is
lib/dee_viz_link.py, the writing is lib/dee_viz_revit.py, the Parameter panel's
work is lib/dee_viz_params.py and Autodesk's cloud is lib/dee_viz_cloud.py.
Opening DeeViz and checking parameters only read the model; it is changed when
you push to Revit or delete there, fill or add parameters or make their views,
or a saved issues file is imported from Shift+Click.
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
