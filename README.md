# Dee.extension

A pyRevit extension for Revit (the **DeePack** ribbon tab), with a Supabase mirror for updates.

## Folder map

| Folder / file | What it is | Move or rename? |
|---|---|---|
| `DeePack.tab/` | The ribbon. One `*.panel` per ribbon panel, `*.stack` groups stacked buttons, `*.pushbutton` is one tool (`script.py`, `ui.xaml`, `bundle.yaml`). | **No** - pyRevit builds the ribbon from these names. |
| `lib/` | Shared Python modules the tools import by bare name (`dee_*`, `acc_*`) plus shared XAML dialogs. | **No** - 100+ scripts import from here. |
| `startup.py`, `icon.png`, `icon.dark.png` | pyRevit startup hook and extension icons. | **No** - pyRevit expects them at the root. |
| `installer/` | Inno Setup script (`Dee.extension.iss`); built setup lands in `installer/Output/`. | |
| `docs/` | Help site: `index.html` and one page per tool in `docs/pages/`. | |
| `tools/checks/` | Repo health checks (bundles, installer, self-calls, tool categories, WPF imports). Run from the repo root, e.g. `python tools/checks/check_bundles.py`. | |
| `tools/icons/` | Ribbon icon generator: `python tools/icons/dee_icons.py`. | |
| `tools/` (publish scripts) | Release pipeline to the Supabase mirror: `publish_mirror.bat`, `publish_supabase.py`, `verify_mirror.py`, `setup_mirror_bucket.py`, `link_publish_key.py`. The GitHub workflow calls these paths. | **No** - CI and the secret config depend on the location. |
| `.github/workflows/` | Mirrors every push to `master` to Supabase. | |
| `acc_config.example.json` | Template for `acc_config.json` (real credentials, never committed). | |

## Not in git (per machine)

`acc_config.json`, `.codex/`, `dee_control_panel.json`, ACC caches, `dashboard/`, `logs/`.

## Panels in `DeePack.tab`

Ribbon order (folder name -> ribbon title): Mode, Models (Session), Cloud, Lazy (DeeLazy), Coordination (Links),
Masterplan, Model, Additions, Rooms (Rooms & QS), Datums, ViewsDatums (Views & Sheets), SheetsExport (Export),
Health, Align, Tools (AI), About. Folder names are kept stable because `lib/` code and
`dee_control_panel.json` refer to them; only the `title:` in each panel's `bundle.yaml` changes.
Retired bundles live in `_archive/` (currently DeeCoord, superseded by DeeBIMview).
Each documented tool has a help page in `docs/pages/<ToolName>.html`.

## Before you push

```
python tools/checks/check_bundles.py
python tools/checks/check_iss.py
python tools/checks/check_self_calls.py
python tools/checks/check_lib_calls.py
python tools/checks/test_schedule_core.py
```

After touching `lib/acc_upload.py`, `lib/acc_auth.py` or the ACC folder picker (no Revit, no Autodesk sign-in needed):

```
powershell -ExecutionPolicy Bypass -File tools/checks/run_ironpython.ps1 tools/checks/test_acc_upload.py
```

After touching `lib/dee_native_dialogs.py` (same IronPython runner, real message boxes):

```
powershell -ExecutionPolicy Bypass -File tools/checks/run_ironpython.ps1 tools/checks/test_native_dialogs.py
```

After touching `lib/dee_background.py`'s crash handling (same runner; no Revit needed):

```
powershell -ExecutionPolicy Bypass -File tools/checks/run_ironpython.ps1 tools/checks/test_background_crash.py
```

and, for the real thing, the crash probe (opens a few background Revits that misbehave on purpose; an "Error Report" window may flash for a moment):

```
pyrevit run "D:\<path to>\Dee.extension\tools\checks\crash_recovery_probe.py" --revit=2024
```

After touching DeeNWCs' background export (`nwc_worker.py`, `lib/dee_background.py`), run it for real with two Revits (needs `pyrevit` on the PATH and the Navisworks exporter for that Revit year; opens two background Revits and really exports):

```
pyrevit run "D:\<path to>\Dee.extension\tools\checks\nwc_background_probe.py" --revit=2024
```

After touching DeeIFC (`DeeIFC.pushbutton`, `lib/dee_ifc_service.py`, or the add-in lookup in `lib/dee_background.py`), run its live probe from a normal shell. It starts a Revit with the IFC exporter loaded, builds a host with a normal, a moved and a MIRRORED link, exports it for real and reads the IFC files back to check where every wall landed (needs the IFC exporter for that Revit year; the log is `tools/checks/themes/ifc_probe_<year>.log`):

```
python tools/checks/ifc_probe.py --revit=2024
```

The pure helpers have their own tests, which also run in pyRevit's IronPython: `python tools/checks/test_ifc_service.py`.

After touching DeeSchedule or a tool's `scheduled_run()`, also run the live probe (builds its own model):

```
pyrevit run "D:\<path to>\Dee.extension\tools\checks\schedule_probe.py" --revit=2024
```

To prove the extension still loads in each installed Revit (headless, takes a few minutes each):

```
pyrevit run "D:\<path to>\Dee.extension\tools\checks\revit_compat_probe.py" --revit=2024
pyrevit run "D:\<path to>\Dee.extension\tools\checks\revit_compat_probe.py" --revit=2026
```

The script path must be absolute: `pyrevit run` resolves a relative path against a temp folder and silently runs nothing.
