# -*- coding: utf-8 -*-
"""
DeeLazy.modules
Registry of available DeeLazy tool modules. This is the ONLY file the
home window (controller.py) reads to know what tools exist - adding a
future module (Sheets, Dimensions, Levels, Grids, ...) means:

  1. Create modules/your_module.py exposing a TOOL_INFO dict:
     TOOL_INFO = {
         "id": "your_module",           # unique, stable, used as a key
         "title": "Your Module",        # shown on the card
         "description": "One sentence for the card.",
         "icon": u"\U0001F527",         # one emoji reflecting the tool's
                                         # function - controller.py renders
                                         # it via Segoe UI Emoji; omitting
                                         # this key falls back to a generic
                                         # wrench rather than erroring
         "category": "Views & Sheets",  # group on the launcher - one of
                                         # controller.CATEGORIES, or any
                                         # new name (shown as its own
                                         # group); omitted -> "Other"
         "launch": launch_function,     # def launch(uiapp): opens the
                                         # module's own window - owns
                                         # its own XAML/logic entirely
     }
  2. Add one line to REGISTERED_MODULES below.

No other file (script.py, controller.py, ui.xaml, utils.py, or any
OTHER module) ever needs to change to add a new tool - this is the
single seam the whole framework is built around, per the requirement
that future modules must not require modifying existing code.
"""
from modules import view_cropping
from modules import fill_conversion
from modules import dee_sselect
from modules import dee_viewsheet
from modules import dee_view_select
from modules import dee_draft_coper
from modules import dee_fupdate
from modules import dee_line_tag
from modules import dee_aselect
from modules import dee_bulk_rename
from modules import dee_vtemp
from modules import dee_para_value
from modules import dee_links_into_views
from modules import dee_dependent_views
from modules import dee_view_to_image
from modules import dee_urs_files
from modules import dee_remove_links
from modules import dee_text_to_lines
from modules import dee_cad_to_draft
from modules import dee_hatch
from modules import dee_2d_conversion
from modules import dee_updater
from modules import dee_model_wipe
from modules import dee_issue

REGISTERED_MODULES = [
    view_cropping.TOOL_INFO,
    fill_conversion.TOOL_INFO,
    dee_sselect.TOOL_INFO,
    dee_viewsheet.TOOL_INFO,
    dee_view_select.TOOL_INFO,
    dee_draft_coper.TOOL_INFO,
    dee_fupdate.TOOL_INFO,
    dee_line_tag.TOOL_INFO,
    dee_aselect.TOOL_INFO,
    dee_bulk_rename.TOOL_INFO,
    dee_vtemp.TOOL_INFO,
    dee_para_value.TOOL_INFO,
    dee_links_into_views.TOOL_INFO,
    dee_dependent_views.TOOL_INFO,
    dee_view_to_image.TOOL_INFO,
    dee_urs_files.TOOL_INFO,
    dee_remove_links.TOOL_INFO,
    dee_text_to_lines.TOOL_INFO,
    dee_cad_to_draft.TOOL_INFO,
    dee_hatch.TOOL_INFO,
    dee_2d_conversion.TOOL_INFO,
    dee_updater.TOOL_INFO,
    dee_model_wipe.TOOL_INFO,
    dee_issue.TOOL_INFO,
]
