# PlasmaFlow-BOS

**Research Intern, Plasma Flow Visualization** \
Thanabodee Suddaen (Keng)

A local web tool for Background-Oriented Schlieren (BOS) imaging. It compares a "flow off" shot against a "flow on" shot of a speckled background and maps where the background shifted. That shift is how you can see things that are normally invisible, like a gas jet or the ionic wind from a plasma actuator.

Built with FastAPI and OpenCV on the backend. The frontend is plain HTML/CSS/JS, no build step, no framework.

The numbers it reports (peak, mean, coverage) are brightness-shift values from 0 to 255, not physical units. They're meant for comparing runs done under the same setup, not as absolute measurements. Set a scale (see below) if you want lengths in millimeters instead.

## Install

Python 3.10 or newer.

```bash
git clone https://github.com/thasuddaen/PlasmaFlow-BOS.git
cd PlasmaFlow-BOS
pip install -r requirements.txt
```

## Run

```bash
uvicorn main:app
```

Open `http://127.0.0.1:8000`. Everything runs locally, images never leave your machine.

## The two modes

The home page lets you pick one of two modes.

### Ref / Test Mode (`/reftest`)

The main workflow. Compare one reference photo (flow off) against one test photo (flow on).

1. Upload the two photos.
2. Optionally draw an ROI (a box) if you only want stats from one area, like around the jet.
3. Optionally align the images, turn on denoise, and set colormap/gain for display. Only the Coverage Threshold setting changes the saved numbers, everything else is just how the image looks.
4. Hit Analyze. You get grayscale and color diff images, plus Peak, Mean, and Coverage %.
5. Fill in gas type, flow rate, plasma settings, camera info, etc. if you want them logged.

A few extra tools live in this mode:

- **Named regions / SNR:** draw multiple boxes, tag one as Background (a quiet area, no flow) and others as Signal. You get a table comparing each region's mean against the background, so you can tell a real signal from noise instead of eyeballing it.
- **Noise baseline:** take a second flow-off shot and run it as a control. This shows you how much of a "signal" is actually just shot-to-shot noise before you trust a result.
- **Plasma On/Off compare:** one reference plus two test shots (plasma off and plasma on), analyzed with identical settings side by side.
- **Scale calibration:** mark a known length in the reference photo (like a ruler) so results can be read in millimeters instead of raw pixels.
- **Measure tool:** draw a line anywhere on an image for a quick ad-hoc length or distance readout.

### Video Mode (`/video`)

For scrubbing through a clip instead of working with two still photos.

1. Upload one video clip. You don't need a separate reference photo, both reference and test frames come from the same file.
2. Scrub to a frame where the flow is off and the camera is still, and set it as the reference frame. If you didn't use a remote shutter, avoid the first few seconds, they tend to shake.
3. Scrub through the rest of the clip, or press Play, and watch the diff update live, frame by frame. That live diff is the airflow.
4. Adjust the same Display and Measurement settings as Ref/Test mode.
5. Export a diff video plus per-frame stats when you're happy with the settings.

## Outputs

Every run gets logged to CSV automatically, joined by a shared run ID:

- `runs.csv`: one row per run, with settings and whole-frame stats.
- `roi_regions.csv`: per-region stats and SNR, if you used named regions.
- `video_runs.csv`: one row per video export.

The ZIP download bundles the diff images with a self-contained copy of these rows, including millimeter columns if a scale was set.

## Tests

See `tests/README.md`.

```bash
pip install -r requirements-dev.txt
python tests/test_bos.py       # backend
node tests/frontend_test.js    # frontend, needs: npm install jsdom
```

## Project layout

```
main.py                  FastAPI application entry point
app/config.py            shared defaults and local storage paths
app/routers/             HTML, image and video HTTP endpoints
app/services/            BOS processing, alignment, ROI, rendering, video, export
app/storage/             CSV persistence
static/home.html         Landing page, mode picker
static/index.html        Ref/Test mode page (markup only)
static/video.html        Video mode page (markup only)
static/css/               all styles
static/js/                 frontend logic, split by feature, loaded in order by the HTML:
  core.js                 shared state, mode toggle, sliders, keyboard, fullscreen
  canvas-zoom.js           zoom-to-draw modal, Measure wizard navigation
  roi.js                   Raw/Thresholded toggles, ROI-selection canvas, diff preview
  scale.js                 mm scale calibration
  upload.js                file upload and previews
  regions.js               named signal/background regions (SNR), ROI-box overlays
  measure.js                free-hand Measure tool
  signal-roi.js             full-resolution signal-ROI crop
  persist.js                metadata field persistence
  analyze.js                 Auto sliders, single-run Analyze
  compare.js                  Plasma On/Off compare
  export.js                   ZIP export, result summary table
  video.js                     Video mode logic
bg_patterns/              printable speckle backgrounds
tests/                     backend and frontend regression tests
requirements-dev.txt       Python test dependencies
```

The frontend has no build step, it's plain browser JavaScript. The JS modules share one global scope, so the load order in each HTML file matters if you add a new file.
