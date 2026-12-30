// Descriptions shown when the mouse rests on a setting, button or menu in the editor.
// Written for people who have never used film or a darkroom: say what it does to the photo, then which way is which.
// The directions were checked against the film engine (print exposure really does darken towards the right).
'use strict';

// Each tip: [text, extra]. extra.reset: how to put it back. extra.key: its shortcut. extra.name: title, if not the label on screen.
const DBL = 'Double-click to reset';
const TIP_SECTIONS = {
  'Film stock': 'Which film the photo was “shot” on and which paper it is “printed” on. Together they set the overall look, so start here.',
  'Exposure & white balance': 'How bright the photo is, and whether its light looks warm or cool. Usually the first things to fix.',
  'Negative & enlarger': 'Darkroom controls: how the negative was exposed, and how light passes through it to make the print.',
  'Tone': 'Contrast and how strong the colors are.',
  'Color wheels': 'Tint the dark, middle and bright parts of the photo separately.',
  'Grain & optics': 'The texture of film: grain, glow around lights, softness and sharpness.',
  'Noise reduction': 'Cleans up the speckles that cameras add in low light. This is digital noise, not film grain.',
  'AI Remove': 'Paint over something to take it out of the photo, or have AI put something else there.',
  'Crop & rotate': 'Trim the edges, change the shape or turn the photo. Nothing is cut off for good.',
};
const TIP_ADV_SECTIONS = {
  diff_cam: 'Like a mist filter on the front of the lens. Bright areas glow softly into the dark ones.',
  diff_enl: 'A mist filter in the darkroom instead of on the camera. The dark areas spread softly into the bright ones, for a moodier look.',
  halation: 'Fine control over the glow around bright lights and the softness inside the film.',
  grain: 'Fine control over how the film grain looks.',
  couplers: 'Chemicals inside color film that make its colors richer and its edges crisper. This is the fine tuning.',
  glare: 'The slight haze you see when light reflects off a paper print.',
  chem: 'Changes how the print paper is developed, which mostly sets the contrast of the print. It has no effect when “Scan the film directly” is on.',
  preflash: 'Tints the pre-flash light. Only matters when Pre-flash is above zero.',
  optics: 'Softness from the camera and enlarger lenses, and how the print keeps its brightness.',
  scanner: 'The last step: how the finished print is scanned. Sets the softness, the brightest white and the deepest black.',
  spectral: 'How the photo’s colors are turned into light for the film to “see”. Best left alone.',
  gamut: 'Tames colors that are too strong for film or a screen to show. The standard settings suit almost every photo.',
};
const TIPS = {
  film: 'The film your photo is “shot” on. It has the biggest effect on color, contrast and grain.',
  print: 'The paper or cinema film that the negative is printed on. It changes contrast and color. It has no effect when “Scan the film directly” is on.',
  scan_film: 'Skips the print and shows the film itself. Right for slide film, and switched on for you when you choose one. Negatives will look inverted and orange.',
  auto_exposure: 'Measures each photo and sets a good starting brightness. The Exposure slider then adjusts from there.',
  exposure: 'Makes the photo brighter or darker, as if the camera had let in more or less light. 1 is one stop: twice the light. Right is brighter.',
  temp: 'Left is cooler and bluer, right is warmer and more golden. Zero is how the camera recorded it.',
  tint: 'Left adds green, right adds magenta. Good for fixing greenish indoor light.',
  neg_exposure: 'Gives the film more or less light, then evens out the brightness in the print. The overall brightness stays, but the character changes. Left thins the shadows, for a faded, underexposed look. Right gives a denser negative with solid shadows.',
  print_exposure: 'How much light hits the paper. Like in a real darkroom, more light makes a darker print. Left is brighter, right is darker.',
  y_filter: 'Shifts the print’s color between yellow and blue. Left is yellower, right is bluer.',
  m_filter: 'Shifts the print’s color between magenta and green. Left is more magenta, right is greener.',
  preflash: 'Gives the paper a touch of light before printing. It tones down the bright areas for a softer, more matte look, and makes the photo darker. A little goes a long way.',
  contrast: 'The contrast of the film. Left is flatter and brighter, right is punchier and darker.',
  couplers: 'How much the film’s own chemistry boosts its colors. Left is more muted, right is richer. Very high values can look odd.',
  saturation: 'How strong all the colors are. −100 is black and white. Added at the very end, after the film look.',
  wheel_shadows: ['Tints the darkest parts of the photo. Drag towards a color to add it, and hold Shift for finer moves. The slider makes the shadows darker or brighter.', { reset: 'Double-click the wheel to reset' }],
  wheel_midtones: ['Tints the middle tones, which is where most skin is. Drag towards a color to add it, and hold Shift for finer moves. The slider makes them darker or brighter.', { reset: 'Double-click the wheel to reset' }],
  wheel_highlights: ['Tints the brightest parts, like sky and windows. Drag towards a color to add it, and hold Shift for finer moves. The slider makes them darker or brighter.', { reset: 'Double-click the wheel to reset' }],
  grain: 'Adds the natural texture of the film you chose. Turn it off for a clean, digital look.',
  grain_size: 'How coarse the grain is. 1 is normal for this film. Right is bigger and easier to see.',
  format: 'How big the piece of film is. Small film looks grainier, with more glow. Big film looks smoother and finer.',
  halation: 'The reddish glow that film gets around bright lights and edges. 1 is normal for this film, 0 is none, and right is stronger.',
  scatter: 'Light spreading inside the film, which makes the photo a little softer. 1 is normal, and right is softer.',
  sharpen: 'Crisps up edges when the print is scanned. Too much looks harsh.',
  nr_ai: 'Removes digital noise with AI, on your Mac and for free. Best for photos taken in low light. The film grain is still added on top.',
  nr_ai_amount: 'How much noise AI denoise removes. Lower keeps a little natural texture. Speckles of color are always removed.',
  nr_luma: 'Smooths grainy light and dark speckles by hand. Right is smoother, but too much looks like plastic. Works with or without AI denoise.',
  nr_detail: 'How much fine texture Luminance leaves alone. Right keeps more detail, and more noise. It has no effect while Luminance is 0.',
  nr_color: 'Removes red, green and blue speckles by hand, which often show up in dark areas. Right removes more.',
};
// The film and print menus also say what the chosen one is like.
const TIP_STOCKS = {
  kodak_portra_160: 'Soft and natural, with fine grain and gentle skin tones.',
  kodak_portra_400: 'The all-round portrait favorite: warm, natural skin and gentle contrast.',
  kodak_portra_800: 'Portra for low light: warm, with more grain.',
  kodak_portra_800_push1: 'Portra 800 developed longer: more contrast, color and grain.',
  kodak_portra_800_push2: 'Portra 800 developed much longer: strong contrast and grain.',
  kodak_ektar_100: 'Very fine grain and vivid color. Great for landscapes.',
  kodak_gold_200: 'Warm and golden, like family snapshots.',
  kodak_ultramax_400: 'An everyday film with punchy, warm color.',
  fujifilm_c200: 'An everyday film, a little cooler and greener than Kodak Gold.',
  fujifilm_pro_400h: 'Soft and airy with cool greens. A wedding classic.',
  fujifilm_xtra_400: 'An everyday film with lively greens and reds.',
  fujifilm_provia_100f: 'Slide film with clean, neutral color.',
  fujifilm_velvia_100: 'Slide film famous for very strong color and contrast. Made for landscapes.',
  kodak_ektachrome_100: 'Slide film with clean color, slightly cool.',
  kodak_kodachrome_64: 'The classic slide film: rich reds and deep contrast.',
  kodak_vision3_50d: 'Movie film for bright daylight, with very fine grain.',
  kodak_vision3_250d: 'Movie film for daylight. Soft contrast and lots of range.',
  kodak_vision3_200t: 'Movie film made for warm indoor light, with fine grain.',
  kodak_vision3_500t: 'Movie film for night scenes and indoor light, with more grain.',
  kodak_verita_200d: 'Movie film made for daylight.',
  bw_doublex_normal: 'Classic black and white movie film.',
  bw_doublex_push1: 'Double-X developed longer, for more contrast.',
  bw_doublex_push2: 'Double-X developed much longer, for strong contrast.',
  bw_doublex_soft: 'Double-X developed for less time, for soft, gentle contrast.',
  bw_trix_reversal: 'Black and white film that gives a positive image straight away, like a slide.',
  kodak_portra_endura: 'Photo paper made for portraits: natural color and gentle contrast.',
  kodak_supra_endura: 'Photo paper with a bit more contrast and color than Portra Endura.',
  kodak_ultra_endura: 'Photo paper with the strongest color of the Endura family.',
  kodak_endura_premier: 'Professional photo paper with rich color and deep blacks.',
  kodak_ektacolor_edge: 'Everyday photo lab paper.',
  fujifilm_crystal_archive_typeii: 'Everyday Fujifilm photo lab paper.',
  kodak_2383: 'The film that movies are printed on for cinemas. Strong contrast: the classic movie look.',
  kodak_2393: 'Cinema print film with deeper blacks and stronger color than 2383.',
  bw_print_2302_normal: 'Black and white cinema print film.',
  bw_print_2302_hard: 'Black and white cinema print film, developed for more contrast.',
  bw_print_2302_soft: 'Black and white cinema print film, developed for less contrast.',
};
const TIP_FAMILIES = {
  glimmerglass: 'the most subtle, a gentle softness', black_pro_mist: 'a classic glow that also softens contrast',
  pro_mist: 'a wider, dreamier glow', cinebloom: 'the widest glow, soft and hazy',
};
const TIP_DIFFUSION = {
  active: 'Turns the filter on or off.',
  filter_family: `The kind of mist filter. ${Object.entries(TIP_FAMILIES).map(([k, v]) => `${{ glimmerglass: 'Glimmerglass', black_pro_mist: 'Black Pro-Mist', pro_mist: 'Pro-Mist', cinebloom: 'CineBloom' }[k]}: ${v}.`).join(' ')}`,
  strength: 'How strong the filter is, using the same numbers as the real ones: 0.125 is a 1/8 filter, 0.25 is a 1/4, and so on. Right is stronger.',
  spatial_scale: 'How far the glow spreads. 1 is normal, and right is wider.',
  halo_warmth: 'The color of the glow. Left is cooler, right is warmer at its outer edge.',
  core_intensity: 'How much of the light goes into the small, tight glow right around bright spots.',
  core_size: 'How wide the small, tight glow is.',
  halo_intensity: 'How much of the light goes into the middle-sized glow.',
  halo_size: 'How wide the middle-sized glow is.',
  bloom_intensity: 'How much of the light goes into the widest, haziest glow.',
  bloom_size: 'How wide the haziest glow is.',
};
const TIP_ADV = {
  'film_render.halation.active': 'Turns all glow (halation) and film softness (scatter) on or off.',
  'film_render.halation.scatter_spatial_scale': 'How far light spreads inside the film. 1 is normal, and right is softer.',
  'film_render.halation.halation_spatial_scale': 'How wide the reddish glow around lights is. 1 is normal, and right is wider.',
  'film_render.halation.boost_ev': 'Makes very bright spots even brighter before the glow is added, so lamps and the sun glow more. 0 is off. Shows in the full simulation and in exports.',
  'film_render.halation.protect_ev': 'How bright a spot must be before “boost ev” touches it. Right limits it to the very brightest spots.',
  'film_render.halation.boost_range': 'How gradually “boost ev” comes in.',
  'film_render.halation.scatter_core_um': 'How wide the fine softness is, for red, green and blue.',
  'film_render.halation.scatter_tail_um': 'How far the faint, wide softness reaches, for red, green and blue.',
  'film_render.halation.scatter_tail_weight': 'How much of the softness is the faint, wide kind, for red, green and blue.',
  'film_render.halation.halation_strength': 'How strong the glow is in red, green and blue. Red is usually the strongest, which is why the glow looks red.',
  'film_render.halation.halation_first_sigma_um': 'How wide the glow is in red, green and blue. In real film, this depends on how thick the film is.',
  'film_render.halation.halation_n_bounces': 'How many times light bounces inside the film. More bounces make a wider, smoother glow.',
  'film_render.halation.halation_bounce_decay': 'How much glow is left after each bounce. Higher makes the outer glow stronger.',
  'film_render.halation.halation_renormalize': 'Keeps the overall brightness steady when the glow is added. When off, the glow also lifts the shadows a little.',
  'film_render.grain.sublayers_active': 'Builds the grain from several layers, like real film. Leave it on for the most natural look.',
  'film_render.grain.particle_scale': 'The size of the grain in red, green and blue.',
  'film_render.grain.particle_scale_layers': 'The size of the grain in each layer of the film: fast, middle and slow.',
  'film_render.grain.density_min': 'How much grain shows in the clearest parts of the film, for red, green and blue.',
  'film_render.grain.uniformity': 'How evenly the grain is spread, for red, green and blue. Lower is rougher.',
  'film_render.grain.blur': 'Softens the grain. Right is softer.',
  'film_render.grain.blur_dye_clouds_um': 'Softens the edges of each speck of grain. You only see it when zoomed in very far.',
  'film_render.grain.micro_structure': 'Tiny texture inside the grain. You only see it at extreme enlargements.',
  'film_render.dir_couplers.active': 'Turns the film’s color-boosting chemistry on or off. When off, colors are more muted.',
  'film_render.dir_couplers.inhibition_samelayer': 'How strongly each color layer holds itself back. Affects contrast within each color.',
  'film_render.dir_couplers.inhibition_interlayer': 'How strongly the color layers hold each other back. Right gives richer colors.',
  'film_render.dir_couplers.gamma_samelayer_rgb': 'How much the red, green and blue layers each hold themselves back.',
  'film_render.dir_couplers.gamma_interlayer_r_to_gb': 'How much the red layer holds back the green and blue layers.',
  'film_render.dir_couplers.gamma_interlayer_g_to_rb': 'How much the green layer holds back the red and blue layers.',
  'film_render.dir_couplers.gamma_interlayer_b_to_rg': 'How much the blue layer holds back the red and green layers.',
  'film_render.dir_couplers.diffusion_size_um': 'How far the chemistry spreads. Affects how crisp edges look, and color a little.',
  'film_render.dir_couplers.diffusion_tail_um': 'How far the faintest part of the chemistry spreads.',
  'film_render.dir_couplers.diffusion_tail_weight': 'How much of the chemistry spreads that far.',
  'print_render.glare.active': 'Turns the paper haze on or off.',
  'print_render.glare.percent': 'How much haze there is. Right makes the blacks lighter and more faded.',
  'print_render.glare.roughness': 'How uneven the haze is. 0 is perfectly even.',
  'print_render.glare.blur': 'Smooths out the unevenness in the haze.',
  'print_render.density_curves_morph.active': 'Turns the print chemistry controls on or off. Moving one of them turns it on for you.',
  'print_render.density_curves_morph.gamma_factor': 'The contrast of the print. Left is softer, right is punchier. The overall brightness stays about the same.',
  'print_render.density_curves_morph.gamma_factor_fast': 'Contrast, mostly in the bright parts of the print. Left is softer, right is punchier.',
  'print_render.density_curves_morph.gamma_factor_slow': 'Contrast, mostly in the dark parts of the print. Left is softer with lighter shadows, right has deeper shadows.',
  'print_render.density_curves_morph.gamma_factor_red': 'The contrast of red only. It can tint the shadows one way and the bright areas the other.',
  'print_render.density_curves_morph.gamma_factor_green': 'The contrast of green only. It can tint the shadows one way and the bright areas the other.',
  'print_render.density_curves_morph.gamma_factor_blue': 'The contrast of blue only. It can tint the shadows one way and the bright areas the other.',
  'print_render.density_curves_morph.developer_exhaustion': 'Acts like tired developer in the darkroom. A very subtle change to how dark and bright areas fade out.',
  'enlarger.preflash_y_filter_shift': 'Tints the pre-flash light between yellow and blue.',
  'enlarger.preflash_m_filter_shift': 'Tints the pre-flash light between magenta and green.',
  'camera.lens_blur_um': 'Makes the photo softer, like an older camera lens. Right is softer.',
  'enlarger.lens_blur': 'Makes the print softer, as if the enlarger were slightly out of focus. Right is softer.',
  'enlarger.print_exposure_compensation': 'Keeps the brightness steady when you move Neg. exposure. When off, Neg. exposure also makes the photo brighter or darker.',
  'enlarger.illuminant': 'The lamp inside the enlarger.',
  'scanner.lens_blur': 'Makes the scan softer. Right is softer.',
  'scanner.white_correction': 'Makes the brightest part of the scan match “white level”.',
  'scanner.white_level': 'How bright the brightest white is. Only works when “white correction” is on.',
  'scanner.black_correction': 'Makes the darkest part of the scan match “black level”.',
  'scanner.black_level': 'How dark the deepest black is. 0 is pure black, and right is more faded. Only works when “black correction” is on.',
  'settings.rgb_to_raw_method': 'The method that turns colors into light. The first one handles strong colors better.',
  'settings.apply_hanatos2025_adaptation_window': 'A fine adjustment to that method. Leave it on.',
  'settings.apply_hanatos2025_adaptation_surface': 'Another fine adjustment to that method. Normally off.',
  'settings.spectral_gaussian_blur': 'Smooths the light that the film “sees”. Normally 0.',
  'io.input_gamut_compress.active': 'Gently tames very strong colors before they reach the film. Leave it on, unless you want the strongest colors untouched.',
  'io.input_gamut_compress.algorithm': 'Two ways to tame strong colors before the film. The difference is small. “xy” is the standard one.',
  'io.input_gamut_compress.knee': 'Where the taming starts, where it ends and how sharply it comes in. A lower third number tames more colors.',
  'io.output_gamut_compress.algorithm': 'How colors that are too strong for the screen are tamed. “cam16ucs” is the standard one. “off” gives the strongest colors, but they can lose detail.',
  'io.output_gamut_compress.knee': 'Where the taming starts, where it ends and how sharply it comes in. A lower third number makes all colors more muted.',
};

// Buttons and menus: [selector, name, text, shortcut]
const TIP_BUTTONS = [
  ['#view-seg [data-view=cull]', 'Cull', 'Look through a memory card or folder, and choose which photos to keep before importing them.', 'C'],
  ['#view-seg [data-view=library]', 'Library', 'See all your photos in a grid. Rate them, select several and edit them together.', 'G'],
  ['#view-seg [data-view=develop]', 'Develop', 'Edit one photo up close.', 'D'],
  ['#f-rating', 'Star filter', 'Show only photos with at least this many stars. Press 1 to 5 on a photo to give it stars.'],
  ['#f-flag', 'Flag filter', 'Show only the photos you picked or rejected, or hide the rejected ones. Press P to pick a photo and X to reject it.'],
  ['#f-text', 'Filter by name', 'Type part of a file name to show only the photos that match.'],
  ['#btn-export', 'Export', 'Save finished copies of your photos as JPEG, TIFF or PNG. Your originals are never changed.', '⌘⇧E'],
  ['#btn-feedback', 'Feedback', 'Report something that went wrong, or ask for a new feature.'],
  ['#btn-help', 'Help', 'Every keyboard shortcut, the tour, updates, and the switch for these descriptions.', '?'],
  ['#b-copy', 'Copy', 'Copies the look of the photo you are on. Crops and AI removals are left out. Press ⌘⇧C to choose what to copy.', '⌘C'],
  ['#b-paste', 'Paste', 'Puts the copied look on every selected photo.', '⌘V'],
  ['#b-sync', 'Sync', 'Puts the look of the photo you are on onto the other selected photos. You choose which settings to share.', '⌘⇧S'],
  ['#b-prev', 'Previous', 'Copies the look of the last photo you were on to this one. Handy for a series.', '⌘⌥V'],
  ['#b-reset', 'Reset', 'Puts all settings of the selected photos back to the start, including crops and AI removals. You can undo it with ⌘Z.', '⌘⇧R'],
  ['#left label.check', 'Auto sync', 'When several photos are selected, every change you make goes to all of them.'],
  ['#left .panel.grow > h3', 'Presets', 'Ready-made looks. Hover over one to preview it on your photo, and click to use it. ＋ saves your current look as a new preset.'],
  ['#hist', 'Histogram', 'Shows how much of the photo is dark (left), medium (middle) and bright (right). A pile against either edge can mean lost detail there.'],
  ['.adv-hdr', 'Advanced', 'Finer control for when you want it. Everything below already has sensible settings for your film. “Expert” shows every technical setting too.'],
  ['#t-autowb', 'Auto white balance', 'Measures each selected photo and sets Temperature and Tint, so that whites and grays look neutral.', '⇧⌘U'],
  ['#t-wheels-reset', 'Reset wheels', 'Puts all three color wheels back to the middle.'],
  ['#t-noise', 'Compare at 100%', 'See the photo at full size with a before and after, to judge the noise reduction properly.', 'N'],
  ['.heal-seg [data-t=remove]', 'Remove', 'Paint over something and it disappears. Runs on your Mac, for free.'],
  ['.heal-seg [data-t=gen]', 'Generate', 'Paint an area and describe what should be there. Uses an online AI service with your own key, and sends it that part of the photo.'],
  ['#t-heal', 'Brush tool', 'Start painting over what you want to change. Press Esc when you are done.', 'Q'],
  ['#t-heal-undo', 'Undo last', 'Takes back the last removal or fill on this photo.'],
  ['#t-heal-clear', 'Clear all', 'Takes back every removal and fill on this photo.'],
  ['.row:has(> #t-brush)', 'Brush size', 'How big the brush is. The [ and ] keys change it too.'],
  ['#gen-go', 'Generate', 'Sends the painted area to the AI service, which makes a few versions for you to choose from.'],
  ['#gen-cancel', 'Cancel selection', 'Clears the area you painted, without changing the photo.'],
  ['#gen-settings', 'AI services', 'Choose the AI service, add your key and set how many versions it makes.'],
  ['#t-crop', 'Crop tool', 'Drag the corners to trim the photo. Press Enter to apply, or Esc to cancel.', 'R'],
  ['#t-rotl', 'Rotate left', 'Turns the photo a quarter turn to the left.', '⌘['],
  ['#t-rotr', 'Rotate right', 'Turns the photo a quarter turn to the right.', '⌘]'],
  ['#t-cropreset', 'Reset crop', 'Brings back the whole photo and turns it the way it was.'],
  ['.row:has(> #t-aspect)', 'Aspect', 'The shape of the crop. “Original” keeps the photo’s own shape, 1 : 1 is a square, and 16 : 9 is widescreen. Turn on the crop tool to use it.'],
];

// What to say about the thing under the mouse: { el, name, text, key, reset, now, tech }, or null
function tipFor(target) {
  if (!target || !target.closest) return null;
  const wheel = target.closest('.wheel');
  if (wheel) { const [text, o] = TIPS[wheel.dataset.w]; return { el: wheel, name: wheel.querySelector('label').textContent, text, ...o }; }
  const adv = target.closest('.row[data-adv]');
  if (adv) {
    const path = adv.dataset.adv, f = advFields.get(path);
    const m = /^(?:camera|enlarger)\.diffusion_filter\.(.+)$/.exec(path);
    const text = m ? TIP_DIFFUSION[m[1]] : TIP_ADV[path];
    if (!text && !f.tip) return null;
    return { el: adv, name: f.label.charAt(0).toUpperCase() + f.label.slice(1), text: text || f.tip, reset: 'Double-click the name to reset',
      tech: text && localStorage.getItem('sg.expert') === '1' ? f.tip : '' };
  }
  const row = target.closest('[data-k]');
  if (row && TIPS[row.dataset.k]) {
    const k = row.dataset.k, r = SLIDERS[k], sel = row.querySelector('select');
    const o = { el: row, name: r.label, text: TIPS[k], reset: r.type ? '' : DBL };
    if ((k === 'film' || k === 'print') && sel && TIP_STOCKS[sel.value]) o.now = [stockName(sel.value), TIP_STOCKS[sel.value]];
    return o;
  }
  const head = target.closest('#controls .sec > .sh');
  if (head) {
    const sec = head.parentElement, name = head.firstElementChild.textContent;
    const text = sec.dataset.sec ? TIP_ADV_SECTIONS[sec.dataset.sec] : TIP_SECTIONS[name];
    return text ? { el: head, name, text } : null;
  }
  for (const [s, name, text, key] of TIP_BUTTONS) { const el = target.closest(s); if (el) return { el, name, text, key }; }
  return null;
}

const Tips = {
  on: localStorage.getItem('sg.tips') !== '0',
  el: null, card: null, timer: null, hiddenAt: 0,
  set(on) { this.on = on; localStorage.setItem('sg.tips', on ? '1' : '0'); if (!on) { this.hide(); this.giveBackTitles(); } },
  // the browser's own little yellow label would show up on top of ours; keep it for when descriptions are off
  takeTitles(el) {
    for (const x of [el, ...el.querySelectorAll('[title]')]) if (x.title) { x.dataset.title = x.title; x.removeAttribute('title'); }
  },
  giveBackTitles() { for (const x of document.querySelectorAll('[data-title]')) { x.title = x.dataset.title; delete x.dataset.title; } },
  over(e) {
    if (!this.on || e.buttons || document.querySelector('#tour')) return;
    const t = tipFor(e.target);
    if (t && t.el === this.el) return;   // still on the same setting (or it was used, and stays quiet until the mouse leaves)
    this.hide(); this.el = t && t.el;
    if (!t) return;
    this.takeTitles(t.el);
    this.timer = setTimeout(() => this.show(t), performance.now() - this.hiddenAt < 300 ? 120 : 600);
  },
  // the mouse was used or something moved: out of the way, without forgetting where the mouse is
  hide() {
    clearTimeout(this.timer);
    if (this.card && !this.card.classList.contains('hidden')) { this.card.classList.add('hidden'); this.hiddenAt = performance.now(); }
  },
  show(t) {
    if (!t.el.isConnected || !t.el.getClientRects().length) return;
    if (!this.card) { this.card = document.createElement('div'); this.card.id = 'tip'; this.card.setAttribute('role', 'tooltip'); document.body.appendChild(this.card); }
    const c = this.card; c.replaceChildren();
    const add = (cls, text, to = c, tag = 'div') => { const d = document.createElement(tag); d.className = cls; d.textContent = text; to.appendChild(d); return d; };
    const h = add('tip-h', ''); add('', t.name, h, 'b');
    if (t.key) add('', isMac ? t.key : t.key.replace('⌘', 'Ctrl+').replace('⇧', 'Shift+').replace('⌥', 'Alt+'), h, 'kbd');
    add('tip-t', t.text);
    if (t.now) { const n = add('tip-now', ''); add('', t.now[0] + ': ', n, 'b'); n.append(t.now[1]); }
    if (t.tech) add('tip-x', 'Technical: ' + t.tech);
    if (t.reset) add('tip-x', t.reset);
    c.classList.remove('hidden');
    // beside the panel, never over the setting itself
    const r = t.el.getBoundingClientRect(), W = innerWidth, H = innerHeight, w = c.offsetWidth, hh = c.offsetHeight, gap = 10;
    const side = t.el.closest('#right, #left, .modal'); let x, y;
    const s = side && side.getBoundingClientRect();
    if (s && s.left - gap - w > 0) { x = s.left - gap - w; y = r.top - 6; }
    else if (s && s.right + gap + w < W) { x = s.right + gap; y = r.top - 6; }
    else { x = r.left + r.width / 2 - w / 2; y = r.bottom + 8 + hh < H ? r.bottom + 8 : r.top - 8 - hh; }
    c.style.left = `${Math.round(Math.max(8, Math.min(W - w - 8, x)))}px`; c.style.top = `${Math.round(Math.max(8, Math.min(H - hh - 8, y)))}px`;
  },
};
document.addEventListener('mouseover', (e) => Tips.over(e));
document.documentElement.addEventListener('mouseleave', () => { Tips.hide(); Tips.el = null; });
for (const ev of ['pointerdown', 'keydown', 'wheel', 'scroll']) document.addEventListener(ev, () => Tips.hide(), { capture: true, passive: true });
window.addEventListener('blur', () => Tips.hide());
