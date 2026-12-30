# Foxden: how to change it and publish an update

- `app/` is the source of truth for the editor. Edit it here, never inside an installed .app.
- Every installed copy reads `updates/latest.json` from the `main` branch. Pushing it releases to all users,
  so publish only when the owner says to.
- The private signing key is on the owner's Macs, in `~/Spektra Gallery Updates/PRIVATE - do not share` (the home folder, not Documents: iCloud syncs Documents).
  Never copy it here, print it or commit it. Sign on the Mac.

## The name
The app was called Spektra Gallery AI until 1.9. Only what people see says Foxden. Never rename the repository, the
`SpektraGalleryAI` folders in `~/Library`, the bundle identifier, the Keychain names, the `Server` header or the
`SPEKTRA_*` variables: installed copies, saved edits and updates depend on them. Updates change the name and the Dock
icon only while the app is open; the name in Finder needs a new .app, made on a Mac by `build/rename_app.sh`.

## Publish an update
1. Change `app/`, and test it.
2. `python3 publish.py prepare --src app --out updates --version X.Y --note "Plain-language change"`
3. Copy `updates/pending.json` to the Mac's `~/Spektra Gallery Updates/` folder and, in that folder, run
   `python3 publish.py sign --key "PRIVATE - do not share/update-signing-key.txt" pending.json`
4. `python3 publish.py finish --src app --out updates SIGNATURE` (refuses a wrong signature)
5. Commit `app/` and `updates/`, and push to `main`. GitHub can take about 5 minutes to serve it.

`boot.py` and `updater.py` live only in the .app and are not changed by updates. Changing them, adding a Python
library or changing the model needs a new full build (`build/build.sh`), a higher `RUNTIME` in `updater.py`, and
`--runtime N` on updates that depend on it.

## Cull screen
`app/cull.py` (reading cards, groups, importing), `app/faces.py` (eyes and focus) and `app/static/cull.js`. The face
models are small, use the onnxruntime already in the .app, and ship inside normal updates in `app/face_models/`
(`publish.py` leaves out folders named `models`). A folder's catalog may have an `include` list: only those photos are
shown. Photos already prepared, edited or marked must never be dropped from it.

## Feedback and bug reports
The Feedback button sends bug reports and feature requests to the owner's private Google Form (`app/feedback.py`), so
nobody needs an account and no email address is in this public repository. The button is hidden while `FORM_ID` is empty.
Changing the form's questions changes their entry numbers. To test, point `SPEKTRA_FEEDBACK_URL` at a local server that
answers `/formResponse`, and `SPEKTRA_LOG` at a log file.

A bug report carries a text made by `app/report.py` from the end of the app's log. To read one: "Newest" is the last
error; each error has a 4-character code made from its kind and place, so the same bug has the same code in every
report; line numbers are for the version under "App"; "Settings" is what differs from `engine.DEFAULTS`, as JSON.
`hide()` takes out names, paths and keys, and the window shows the exact text. New log lines may hold a file name, but
never a key or a prompt. Report problems that aren't exceptions with `report.note()`.

## Saving edits
The page saves one batch at a time (`flushSaves`) and names the folder it belongs to, because an import opens another
folder by itself. Call `leaveFolder()` before loading a different one. A catalog's `missing` holds the edits of photos
whose file is gone; they return with the file, so never clear it. Exports into a folder of photos never replace a file.
The server answers only the app's own page (`_from_app`).

## Noise reduction
`app/denoise.py` runs on the linear photo, after AI Remove and before the film simulation. The AI model is in
`app/denoise_models/` (15 MB, GPLv3, ships inside normal updates; made by `build/denoise_model.py`). On a Mac it runs
on the graphics chip through onnxruntime's CoreML, checks itself against the processor, and falls back to it. Raise
`AI_VERSION` if its result changes, and `COREML_CACHE_KEY` (in the script) if the model does. Thumbnails skip it.

## Hover descriptions
`app/static/tips.js` holds the plain-language text shown when the mouse rests on a setting, button or film. Any new
setting, button or film stock needs an entry there. Check which way a slider goes against the engine before writing it.
The switch is in the ? window.

## First-launch tour
`TOUR_VERSION` in `app/static/app.js` controls the welcome tour. The owner wants it to pop up again after
updates with major changes: for such an update, update `TOUR_STEPS` and raise `TOUR_VERSION` by one.

## Full build
`build/build.sh` was run on Linux: macOS arm64 wheels from PyPI, CPython 3.13 for macOS from the owner's uv install,
a small C launcher compiled with zig, and an ad-hoc signature from `rcodesign`. Paths at its top are from that session
and need adjusting. The LaMa model (`app/models/lama_fp32.onnx`, 208 MB) isn't in this repository; it comes from
https://huggingface.co/Carve/LaMa-ONNX and is also inside the installed .app.
