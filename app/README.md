# Foxden

**A photo editor by Fox Grove Films.**

Formerly **Spektra Gallery AI**. The folders that hold your edits, presets and logs still use the old name, so nothing
has to be moved. On first launch it imports presets and recent folders from the original Spektra Gallery, if you had it.

A fast gallery and batch editor built on [spektrafilm](https://github.com/andreavolpato/spektrafilm)'s spectral film model.
spektrafilm (GPLv3) is © Andrea Volpato, and the film modelling here is powered by `spektrafilm`.

## Launch
Open **Foxden.app**. Python, the film engine and the AI model are all inside it, so there is nothing to
install. It reopens the last folder you worked on. Logs go to `~/Library/Logs/SpektraGalleryAI.log`.
Needs an Apple silicon Mac with macOS 14 or later.

## Updates
When a new version is published, a window offers to install it, as soon as you pause for a moment. Install it, then
restart. If you choose **Later**, it asks again after a day, and **Update available** stays at the top right. You can also
check by hand under **?** > **Check for updates**. Updates are signed: the app refuses anything not signed with the
publisher's key. An update that fails to start twice is skipped and the previous version is used.

## What does this setting do?
Rest the mouse on any setting, button or section title while editing, and a short description appears. To turn the
descriptions off, click **?** and untick **Describe settings when I rest the mouse on them**.

## Why it's fast
* **Live editing on the GPU.** The per-pixel part of spektrafilm (spectral exposure, couplers, print, scan) gets baked into
  a 41³ 3D LUT in about 0.05–0.1 s on every change, and WebGL applies it to a 2048 px preview. Exposure, white balance,
  saturation, grain and halation run in the shader, so they're instant.
* **Real simulation in the background.** About 0.7 s after you stop dragging, the full physical spektrafilm render
  (grain, halation, DIR-coupler diffusion, glare, sharpening) runs at screen size in a worker process and replaces the
  preview. The badge shows "✓ Full simulation". Press `A` to turn this off.
* **Exports use every performance core.** A full-resolution full simulation is split into 1536 px tiles, and the
  tiles render at the same time in separate processes, one per performance core of the Apple chip (as many as memory
  allows, about 3 GB each). A single photo exports several times faster, and a batch keeps every core busy. The
  Export dialog's **Processor cores** setting can use fewer, to keep the Mac responsive.
* **Import once.** RAWs are demosaiced at half size, then cached as linear previews and thumbnails in
  `~/Library/Caches/SpektraGalleryAI`. When the app opens, previews unused for 30 days are removed, then the least
  recently used ones until the total is under 15 GB. The open folder is always kept. To clear them by hand, click the
  folder name > **Clear previews…**.

## Cull before importing
Press `C`, or open a large new folder, to look through a memory card or folder straight away.
* **No import wait.** It shows the JPEG the camera already stored inside each RAW file. Photos on screen load first.
* **Eyes and focus.** Each face gets a close-up marked eyes open, partly closed or closed, and sharp, soft or blurry.
  Photos without faces are checked for focus overall. These are hints: nothing is rejected unless you ask.
* **Groups.** Similar shots taken moments apart are grouped, with a suggested best one. `C` compares a group side by
  side, `Z` zooms to the eyes and `F` steps through the faces. **Suggest picks…** marks many photos at once (⌘Z undoes it).
* **Import only the keepers.** Copy them to a folder (nothing is overwritten, and same-named photos get a new number),
  or leave them in place and open just those in the Library. Stars and flags come along.
* Marks are saved as you go, in `~/Library/Application Support/SpektraGalleryAI/culls`. Card files are only ever read.
* All checks run on the Mac. The models and their licenses are in `face_models/`.

## Lightroom-style workflow
Library grid, filmstrip, star ratings (0–5), pick/reject (P/X/U), filters, copy/paste (⌘C / ⌘⇧C / ⌘V),
paste-previous (⌘⌥V), Sync… (⌘⇧S), Auto Sync, presets with hover preview, crop with aspect lock, rotate, undo/redo,
before/after (`\`), and a background export queue that uses every performance core.
**Auto white balance** (button under Temperature/Tint, or ⇧⌘U) measures the light in each photo and sets
Temperature and Tint so whites and greys come out neutral. It works on every selected photo at once, each with its own
values, as one undoable step. It neutralizes the light before the film stock, so the stock's own colour still shows. Press `?` in the app for every shortcut.

Settings are saved per folder in `~/Library/Application Support/SpektraGalleryAI`. Your original files are never modified.

## Color wheels
Three wheels tint the **shadows**, **midtones** and **highlights**, like the primary wheels (lift, gamma, gain) in
DaVinci Resolve. Drag towards a color to add it; hold Shift for finer moves. The slider under each wheel makes that
range brighter or darker. Double-click a wheel, slider or name to reset it.
* They are applied last, after the film, print and grain, and are identical in the live preview and in exports.
* On black & white film they tone the photo (warm highlights, cool shadows).
* Copy, Sync and presets include them as "Color wheels".

## AI Remove
Press **Q** in Develop (or use **AI Remove → Remove tool**) and paint over anything: people, signs, wires, dust, blemishes.
**LaMa**, an open-source inpainting model (Apache-2.0), fills it in from the surroundings. It runs locally on your Mac,
so photos never leave your computer and there's no per-use cost.
* Removals happen on the linear camera image **before** the film simulation, so grain, halation and colour cover the fill
  like the rest of the frame.
* They're non-destructive. Each one is a brush stroke saved with the photo: ⌘Z undoes it, the panel lists every removal
  (hover to highlight one, ✕ to delete it), and Clear all removes them all. Removals are per photo and aren't included
  in Copy/Sync unless you tick "AI removals".
* `[` / `]` change the brush size, ⌘-scroll zooms in for detail, Esc finishes.
* Each removal takes about 1–4 s on the preview. Exports redo the fill at full resolution.
* Best for small and medium objects. Very large areas get softer fills, because the model works at 512 px.

## ✦ Generate (generative fill: FLUX or Gemini)
In the AI Remove panel, switch to **✦ Generate**, paint an area, describe what should be there ("a wooden bench",
"calm sea", or leave it empty to remove), and press **Generate**. You get 1–4 variations. Click one to try it, then
**Keep**, **Discard** or **More variations**. Pick the service under **⚙︎ AI services**:
* **FLUX.1 Fill [pro]** (Black Forest Labs): a true mask-based inpainting model, the closest to Lightroom's
  Generative Fill. About 5¢ per image, paid with prepaid credits from dashboard.bfl.ai (API → Keys, API → Credits),
  so spending stops when the credits run out. The settings dialog shows your remaining balance.
* **Google Gemini (Nano Banana)**: about 3¢ (2 Lite) to 13¢ (Pro) per image, billed to a Google Cloud billing
  account. Needs billing turned on for the project; the Free Tier allows no image generation.
* Uses your own Gemini API key from Google AI Studio (aistudio.google.com/apikey). A Gemini app subscription doesn't
  include API access, and image models usually need billing enabled on the key. Each variation is one paid image.
  Click **⚙︎ Gemini** to add the key (stored in your Mac's Keychain), pick the model and set the number of variations.
* Only a square crop around the painted area is sent to Google. Only the painted region is used from the result:
  it's colour-matched to the surrounding photo and blended in, so nothing else in the frame changes.
* The variation you choose is saved with the photo (in `~/Library/Application Support/SpektraGalleryAI/generated`),
  so exports use exactly what you approved. Like removals, fills go in before the film simulation and are fully
  undoable.
* Fills come back at about 1024 px for the selected crop, so very large fills on big exports are a little softer
  than the rest of the frame. Grain helps hide it.

## Diffusion filters & advanced options
* **Lens diffusion filter** (in front of the camera) and **enlarger diffusion filter**: Glimmerglass, Black Pro-Mist,
  Pro-Mist and CineBloom, with strength in filter stops (1/8 to 2), spatial scale, halo warmth and core/halo/bloom tuning.
  There are presets for common strengths. Hover one to preview it.
* **Advanced (spektrafilm)**: the original GUI's halation & scatter, advanced grain, DIR couplers, print glare,
  print chemistry, pre-flash filters, lens blurs, illuminant, scanner, spectral reconstruction and gamut compression
  (86 options). They're generated from spektrafilm's own parameter manifest, so you get its labels, ranges and tooltips,
  and each stock's real defaults. Tick **Expert** to show the developer-level options. Changed values are highlighted;
  double-click a name to reset it.
* While you drag, diffusion filters are approximated on the GPU. The full simulation that follows is exact.
  For full-resolution exports, the lens filter is applied to the whole frame before tiling, and the enlarger filter's
  effect is measured on a whole-frame render and added back. Both match an untiled render to within about 0.1%.

## Black & white film
The Film menu has a **Black & white** group, built from spektrafilm's measured B&W profiles (from its development
branch; the released engine has none yet):
* **Kodak Double-X 5222** (B&W negative), at 4 development times: soft (5 min), normal (6.5 min), push +1 (9 min)
  and push +2 (12 min). More development gives more contrast and a little more grain.
* **Kodak Tri-X Reversal 7266** (B&W slide film, scanned directly).
* **Kodak 2302 B&W print film** in the Print menu, with soft (2 min), normal (5 min) and hard (9 min) development.
  Picking a B&W negative selects it automatically. You can also print a colour negative on it.

The film's real spectral sensitivity is used, so Temperature/Tint act like coloured filters on the lens (warmer =
darker skies, like a yellow/orange filter). Grain is single-layer silver grain, and every output (preview, thumbnails,
exports) is neutral monochrome. The profiles are © Andrea Volpato, CC BY-SA 4.0. `bw_profiles/` holds the
originals, the license, and a changelog of how they're adapted (`bwstocks.py`).

## Export modes
* **Full simulation**: the real spektrafilm pipeline. It's slow at full resolution (minutes per 24 MP photo, the
  engine's own cost). Picking a long edge (3000–4000 px) makes it far faster.
* **Fast (LUT)**: exact spektrafilm colour, with grain and halation approximated. Under a second per photo.

## Inputs
RAW (via LibRaw, camera white balance; Nikon High Efficiency NEFs such as the Z6III, Zf, Z8 and Z9 fall back to
macOS's own RAW decoder, so keep macOS up to date for new cameras such as the Nikon ZR; Adobe DNG Converter is used if it's installed and macOS can't read a file), float TIFF/EXR (treated as linear ProPhoto, the spektrafilm convention),
8/16-bit JPEG/PNG/TIFF (treated as sRGB), and HEIC/HEIF (iPhone, Fujifilm .hif) with their embedded colour space (Display P3, sRGB, Rec.2020) and 10-bit precision.

## Noise reduction
Cleans up grainy high-ISO photos before the film simulation, so the film's own grain is still added on top. For a fully
clean photo, turn off **Film grain** as well.
* **AI denoise** runs on your Mac, for free. **AI amount** sets how much of the brightness noise goes; color noise
  always does. Photos can take a moment the first time, and exports a little longer.
* **Luminance, Detail and Color** are manual sliders. They work with or without AI denoise.
* **Compare at 100%…** (`N`) shows before and after at full size, with a line to drag between them.
* The model is RawNIND UtNet2 (GPLv3). Its license is in `denoise_models/`.
