

# PlasmaFlow-BOS

**Research Intern, Plasma Flow Visualization** \
Thanabodee Suddaen (Keng)

A local web tool for Background-Oriented Schlieren (BOS) imaging. It compares a "flow off" shot against a "flow on" shot of a speckled background and shows the brightness differences caused by the background shifting. That shift is how you can see things that are normally invisible, like a gas jet or the ionic wind from a plasma actuator.

Built with FastAPI and OpenCV on the backend. The frontend is plain HTML/CSS/JS, no build step, no framework.

Peak and Mean come from grayscale brightness differences on a 0–255 scale. Peak is the 99th percentile, and Coverage is the percentage of pixels above the Coverage Threshold. They're meant for comparing runs done under the same setup, not as absolute flow measurements. Set a scale (see below) if you want lengths in millimeters.

## Install

Python 3.10 or newer.

```bash
git clone https://github.com/thasuddaen/PlasmaFlow-BOS.git
cd PlasmaFlow-BOS
pip install -r requirements.txt
```

## Run

Run this from the project root (the folder with `main.py`):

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
3. Optionally align the images and turn on denoise. Both can change the calculated stats. Colormap, gain, and noise floor only change the display; Coverage Threshold sets which pixels count toward Coverage.
4. Fill in gas type, flow rate, plasma settings, camera info, etc. if you want them logged.
5. Hit Analyze. You get grayscale and color diff images, plus Peak, Mean, and Coverage %.

A few extra tools live in this mode:

- **Named regions / SNR:** draw multiple boxes, tag one as Background (a quiet area, no flow) and others as Signal. You get a table comparing each region's mean against the background, so you can tell a real signal from noise instead of eyeballing it.
- **Noise baseline:** take a second flow-off shot and run it as a control. This shows you how much of a "signal" is actually just shot-to-shot noise before you trust a result.
- **Plasma On/Off compare:** one reference plus two test shots (plasma off and plasma on), analyzed with identical settings side by side.
- **Scale calibration:** mark a known length in the reference photo (like a ruler) so lengths can be read in millimeters instead of raw pixels.
- **Measure tool:** draw a line anywhere on an image for a quick ad-hoc length or distance readout.

### Video Mode (`/video`)

For scrubbing through a clip instead of working with two still photos.

1. Upload one video clip. You don't need a separate reference photo, both reference and test frames come from the same file.
2. Scrub to a frame where the flow is off and the camera is still, and set it as the reference frame. If you didn't use a remote shutter, avoid the first few seconds, they tend to shake.
3. Scrub through the rest of the clip, or press Play, and watch the diff update live, frame by frame. That live diff is the airflow.
4. Adjust the same Display and Measurement settings as Ref/Test mode.
5. Export a diff video plus per-frame stats when you're happy with the settings.

## Outputs

Image analyses and completed video exports are logged to CSV in the project root. Each image run and its named-region rows share a run ID:

- `runs.csv`: one row per image analysis, with settings and stats from the selected ROI or the whole image.
- `roi_regions.csv`: per-region stats and SNR, if you used named regions.
- `video_runs.csv`: one row per video export.

The image ZIP bundles the diff images with `runs.csv` and `roi_regions.csv` rows for that analysis or comparison. The video ZIP contains the selected diff videos and `frame_stats.csv`, with one row per exported frame. Uploaded clips are stored locally under `videos/`; rendered video files are removed after the ZIP is built.

## Tests

Run the commands below from the project root. You don't need to start the server.

For the backend, install the Python test dependencies and run the suite:

```bash
python -m pip install -r requirements-dev.txt
python -m pytest tests
```

`requirements-dev.txt` includes the app dependencies too. You can also run the same tests with `python tests/test_bos.py`.

The backend tests cover image processing, alignment, ROI/SNR stats, image endpoints, and video upload, frame analysis, and ZIP export. Test logs and uploads go to a temporary folder. The video tests need OpenCV support for MJPG and MP4 encoding.

For the frontend, you need Node.js and npm:

```bash
npm install jsdom
node tests/frontend_test.js
```

This checks the Ref/Test page in jsdom with mock backend responses. If jsdom is missing, the script prints `SKIP` and exits without running the checks. It doesn't replace trying both modes in a real browser.

See [tests/README.md](tests/README.md) for more detail.

## Project layout

```text
PlasmaFlow-BOS/
├── main.py                    FastAPI app, router setup, static files
├── app/
│   ├── config.py              Defaults, CSV headers, storage paths, limits
│   ├── routers/
│   │   ├── pages.py           Home, Ref/Test, and Video pages
│   │   ├── image.py           Image analysis, previews, ROI endpoints
│   │   └── video.py           Video upload, frame analysis, export endpoints
│   ├── services/
│   │   ├── alignment.py       Estimate camera shift from image corners
│   │   ├── bos.py             Diff pipeline, stats, parameter suggestions
│   │   ├── roi.py             ROI cropping, region stats, SNR
│   │   ├── rendering.py       Text footers for result images
│   │   ├── video.py           Video lookup, frame reading, PNG encoding
│   │   └── export.py          Background video export jobs and ZIP output
│   └── storage/
│       └── csv_logger.py      Append rows to CSV logs
├── static/
│   ├── home.html              Landing page and mode picker
│   ├── index.html             Ref/Test page
│   ├── video.html             Video page
│   ├── css/                   Shared and page-specific styles
│   └── js/
│       ├── core.js            Shared state, sliders, keyboard, fullscreen
│       ├── canvas-zoom.js     Zoom view and Measure wizard navigation
│       ├── roi.js             ROI selection, diff preview, view toggles
│       ├── scale.js           Scale calibration in mm
│       ├── upload.js          Image uploads and previews
│       ├── regions.js         Named signal/background regions and overlays
│       ├── measure.js         Line measurements
│       ├── signal-roi.js      Full-resolution signal ROI crops
│       ├── persist.js         Save metadata fields in the browser
│       ├── analyze.js         Auto settings and single-run analysis
│       ├── compare.js         Plasma On/Off comparison
│       ├── export.js          Image ZIP export and result summary table
│       └── video.js           Video mode controls
├── bg_patterns/               Printable speckle backgrounds
├── tests/
│   ├── README.md              Test setup and coverage
│   ├── test_bos.py            Backend regression tests
│   └── frontend_test.js       Ref/Test page regression tests
├── requirements.txt           App dependencies
└── requirements-dev.txt       App and Python test dependencies
```

The frontend has no build step, it's plain browser JavaScript. The JS files share one global scope, so the load order in each HTML file matters if you add a new file.
