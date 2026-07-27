// Video mode: upload, scrub, and diff frames.

let videoId = null;
let fps = 0;
let frameCount = 0;
let durationSec = 0;
let refFrameIdx = 0;
let testFrameIdx = 0;
let roiNorm = null; // {x, y, w, h} normalized 0-1, or null for "whole frame"
let playTimer = null;

// ===== Shared helpers =====
function paintRange(el) {
  const min = +el.min, max = +el.max, val = +el.value;
  const pct = ((val - min) / (max - min)) * 100;
  el.style.backgroundSize = pct + '% 100%';
}

function fmtDuration(sec) {
  if (!sec || !isFinite(sec)) return '0:00.00';
  const m = Math.floor(sec / 60);
  const s = (sec % 60).toFixed(2);
  return `${m}:${s.padStart(5, '0')}`;
}

function frameUrl(idx) {
  return `/video/${videoId}/frame/${idx}`;
}

let diffDebounceTimer;
function scheduleFetchDiff() {
  clearTimeout(diffDebounceTimer);
  diffDebounceTimer = setTimeout(fetchDiff, 120);
}

// ===== Video upload =====
const videoInput = document.getElementById('videoInput');
const videoZone = document.getElementById('videoZone');
videoZone.onclick = () => videoInput.click();
videoZone.ondragover = e => { e.preventDefault(); videoZone.classList.add('over'); };
videoZone.ondragleave = () => videoZone.classList.remove('over');
videoZone.ondrop = e => {
  e.preventDefault();
  videoZone.classList.remove('over');
  if (e.dataTransfer.files[0]) handleVideoFile(e.dataTransfer.files[0]);
};
videoInput.onchange = () => { if (videoInput.files[0]) handleVideoFile(videoInput.files[0]); };

async function handleVideoFile(file) {
  if (playTimer) stopPlay();
  document.getElementById('videoFileName').textContent = file.name;

  const box = document.getElementById('videoPreviewBox');
  box.innerHTML = '';
  const vidEl = document.createElement('video');
  vidEl.src = URL.createObjectURL(file);
  vidEl.controls = true;
  vidEl.muted = true;
  box.appendChild(vidEl);

  const statusEl = document.getElementById('videoUploadStatus');
  statusEl.style.color = 'var(--muted)';
  statusEl.innerHTML = '<span class="spinner"></span>&nbsp; Uploading & reading video metadata…';
  document.getElementById('videoWorkArea').style.display = 'none';
  // Lock the export format checkboxes while a new upload is processing.
  document.getElementById('exportColor').disabled = true;
  document.getElementById('exportGray').disabled = true;

  const fd = new FormData();
  fd.append('video', file);
  try {
    const res = await fetch('/video/upload', { method: 'POST', body: fd });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || `Server error (${res.status})`);
    }
    const data = await res.json();
    videoId = data.video_id;
    fps = data.fps || 0;
    frameCount = data.frame_count;
    durationSec = data.duration || (fps ? frameCount / fps : 0);

    const metaEl = document.getElementById('videoMeta');
    metaEl.style.display = '';
    metaEl.innerHTML = `
      <span><b>${data.width}&times;${data.height}</b></span>
      <span><b>${frameCount}</b> frames</span>
      <span><b>${fps ? fps.toFixed(2) : '?'}</b> fps</span>
      <span><b>${fmtDuration(durationSec)}</b> duration</span>
    `;
    statusEl.textContent = 'Ready. Pick a reference frame below.';

    initScrubbers();
    document.getElementById('videoWorkArea').style.display = '';
    // Upload done, unlock the format checkboxes.
    document.getElementById('exportColor').disabled = false;
    document.getElementById('exportGray').disabled = false;
  } catch (err) {
    statusEl.style.color = '#f0616d';
    statusEl.textContent = 'Upload failed: ' + err.message;
  }
}

// ===== Scrubbers =====
const refScrubber = document.getElementById('refScrubber');
const testScrubber = document.getElementById('testScrubber');

function initScrubbers() {
  refScrubber.max = frameCount - 1;
  testScrubber.max = frameCount - 1;
  refFrameIdx = 0;
  testFrameIdx = Math.min(frameCount - 1, Math.max(1, Math.round(frameCount * 0.25)));
  refScrubber.value = refFrameIdx;
  testScrubber.value = testFrameIdx;
  roiNorm = null;
  updateRoiInfo();

  updateExportEstimate();

  updateRefPreview();
  updateTestPreview();
}

function updateRefPreview() {
  document.getElementById('refFrameImg').src = frameUrl(refFrameIdx);
  document.getElementById('roiRefImg').src = frameUrl(refFrameIdx);
  document.getElementById('refScrubReadout').textContent = `Frame ${refFrameIdx} · ${fmtDuration(fps ? refFrameIdx / fps : 0)}`;
}

function updateTestPreview() {
  document.getElementById('testScrubReadout').textContent = `Frame ${testFrameIdx} · ${fmtDuration(fps ? testFrameIdx / fps : 0)}`;
  // Skip debounce while playing.
  if (playTimer) fetchDiff(); else scheduleFetchDiff();
}

refScrubber.addEventListener('input', () => {
  refFrameIdx = +refScrubber.value;
  updateRefPreview();
  scheduleFetchDiff();
});
testScrubber.addEventListener('input', () => {
  if (playTimer) stopPlay();
  testFrameIdx = +testScrubber.value;
  updateTestPreview();
});

// ===== Play / Pause =====
document.getElementById('playBtn').onclick = () => { playTimer ? stopPlay() : startPlay(); };

function startPlay() {
  if (!videoId) return;
  document.getElementById('playBtn').innerHTML = '&#10074;&#10074; Pause';
  const rate = 24; // frames per second
  playTimer = setInterval(() => {
    let next = testFrameIdx + 1;
    if (next > frameCount - 1) next = 0;
    testFrameIdx = next;
    testScrubber.value = next;
    updateTestPreview();
  }, 1000 / rate);
}
function stopPlay() {
  clearInterval(playTimer);
  playTimer = null;
  document.getElementById('playBtn').innerHTML = '&#9654; Play';
}

// ===== Live diff fetch =====
let diffFetching = false;
let diffPending = false; // settings/frame changed again while a fetch was in flight
async function fetchDiff() {
  if (!videoId) return;
  if (diffFetching) { diffPending = true; return; }
  diffFetching = true;
  diffPending = false;

  const statusEl = document.getElementById('diffStatus');
  statusEl.style.color = 'var(--muted)';
  statusEl.innerHTML = '<span class="spinner"></span>&nbsp; Computing diff…';

  const fd = new FormData();
  fd.append('ref_frame', refFrameIdx);
  fd.append('test_frame', testFrameIdx);
  fd.append('colormap', document.getElementById('colormapSel').value);
  fd.append('gain', document.getElementById('gainSlider').value);
  fd.append('threshold', document.getElementById('threshSlider').value);
  fd.append('noise_floor', document.getElementById('floorSlider').value);
  fd.append('align', document.getElementById('alignToggle').checked ? 'true' : 'false');
  fd.append('denoise', document.getElementById('denoiseToggle').checked ? 'true' : 'false');
  if (roiNorm) {
    fd.append('roi_x', roiNorm.x.toFixed(6));
    fd.append('roi_y', roiNorm.y.toFixed(6));
    fd.append('roi_w', roiNorm.w.toFixed(6));
    fd.append('roi_h', roiNorm.h.toFixed(6));
  }

  try {
    const res = await fetch(`/video/${videoId}/analyze_frame`, { method: 'POST', body: fd });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || `Server error (${res.status})`);
    }
    const data = await res.json();
    document.getElementById('grayDiffImg').src = 'data:image/png;base64,' + data.grayscale;
    document.getElementById('colorDiffImg').src = 'data:image/png;base64,' + data.color;
    document.getElementById('colorCmapName').textContent = document.getElementById('colormapSel').value;
    if (data.raw) document.getElementById('rawDiffImg').src = 'data:image/png;base64,' + data.raw;
    if (data.thresholded) document.getElementById('threshDiffImg').src = 'data:image/png;base64,' + data.thresholded;

    document.getElementById('diffGrid').style.display = '';
    document.getElementById('statRow').style.display = '';
    document.getElementById('rawThreshToggles').style.display = '';
    if (data.stats) {
      document.getElementById('statPeak').textContent = data.stats.peak;
      document.getElementById('statMean').textContent = data.stats.mean;
      document.getElementById('statCoverage').textContent = data.stats.coverage + '%';
    }
    statusEl.textContent = '';
  } catch (err) {
    statusEl.style.color = '#f0616d';
    statusEl.textContent = 'Diff failed: ' + err.message;
  } finally {
    diffFetching = false;
    if (diffPending) { diffPending = false; fetchDiff(); }
  }
}

// ===== Raw / Thresholded toggles =====
function toggleBox(boxId, btnId, showLabel, hideLabel) {
  const box = document.getElementById(boxId);
  const btn = document.getElementById(btnId);
  const visible = box.style.display !== 'none';
  box.style.display = visible ? 'none' : 'grid';
  btn.textContent = visible ? showLabel : hideLabel;
}
document.getElementById('showRawBtn').onclick = () => toggleBox('rawBox', 'showRawBtn', 'Show Raw', 'Hide Raw');
document.getElementById('showThreshBtn').onclick = () => toggleBox('threshBox', 'showThreshBtn', 'Show Thresholded', 'Hide Thresholded');

// ===== Settings (Display / Measurement) =====
document.getElementById('gainSlider').addEventListener('input', e => {
  document.getElementById('gainVal').textContent = parseFloat(e.target.value).toFixed(1) + '×';
  paintRange(e.target);
  scheduleFetchDiff();
});
document.getElementById('colormapSel').addEventListener('change', scheduleFetchDiff);

// Align / Denoise toggles (change the saved numbers).
[['alignToggle', 'alignState'], ['denoiseToggle', 'denoiseState']].forEach(([toggleId, stateId]) => {
  const toggle = document.getElementById(toggleId);
  const state = document.getElementById(stateId);
  toggle.addEventListener('change', () => {
    state.textContent = toggle.checked ? 'On' : 'Off';
    scheduleFetchDiff();
  });
});

function bindSliderNumber(sliderId, numberId) {
  const slider = document.getElementById(sliderId);
  const number = document.getElementById(numberId);
  const min = +slider.min, max = +slider.max;
  const clamp = val => {
    let v = Math.round(+val);
    if (Number.isNaN(v)) v = +slider.value;
    return Math.min(max, Math.max(min, v));
  };
  slider.addEventListener('input', () => { number.value = slider.value; paintRange(slider); scheduleFetchDiff(); });
  number.addEventListener('input', () => { if (number.value === '') return; slider.value = number.value; paintRange(slider); });
  number.addEventListener('blur', () => { const v = clamp(number.value); number.value = v; slider.value = v; paintRange(slider); scheduleFetchDiff(); });
}
bindSliderNumber('floorSlider', 'floorVal');
bindSliderNumber('threshSlider', 'threshVal');
['gainSlider', 'floorSlider', 'threshSlider'].forEach(id => paintRange(document.getElementById(id)));

// Auto-fills a slider from /suggest_params.
async function autoSuggest(field, slider, numberEl) {
  if (!videoId) return;
  const fd = new FormData();
  fd.append('ref_frame', refFrameIdx);
  fd.append('test_frame', testFrameIdx);
  fd.append('align', document.getElementById('alignToggle').checked ? 'true' : 'false');
  fd.append('denoise', document.getElementById('denoiseToggle').checked ? 'true' : 'false');
  if (roiNorm) {
    fd.append('roi_x', roiNorm.x.toFixed(6));
    fd.append('roi_y', roiNorm.y.toFixed(6));
    fd.append('roi_w', roiNorm.w.toFixed(6));
    fd.append('roi_h', roiNorm.h.toFixed(6));
  }
  const res = await fetch(`/video/${videoId}/suggest_params`, { method: 'POST', body: fd });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || `Server error (${res.status})`);
  }
  const data = await res.json();
  slider.value = data[field];
  numberEl.value = slider.value;
  paintRange(slider);
}
document.getElementById('autoFloorBtn').onclick = async () => {
  try { await autoSuggest('noise_floor', document.getElementById('floorSlider'), document.getElementById('floorVal')); scheduleFetchDiff(); }
  catch (err) { document.getElementById('diffStatus').textContent = 'Auto failed: ' + err.message; }
};
document.getElementById('autoThreshBtn').onclick = async () => {
  try { await autoSuggest('threshold', document.getElementById('threshSlider'), document.getElementById('threshVal')); scheduleFetchDiff(); }
  catch (err) { document.getElementById('diffStatus').textContent = 'Auto failed: ' + err.message; }
};

// ===== ROI =====
const roiCanvas = document.getElementById('roiCanvas');
const roiCtx = roiCanvas.getContext('2d');
let roiDragging = false;
let roiStart = { x: 0, y: 0 };
let roiEnd = { x: 0, y: 0 };
let roiActive = false;

function sizeRoiCanvas() {
  const img = document.getElementById('roiRefImg');
  if (!img.naturalWidth) return;
  roiCanvas.width = img.clientWidth;
  roiCanvas.height = img.clientHeight;
  drawRoiCanvas();
}
document.getElementById('roiRefImg').addEventListener('load', sizeRoiCanvas);
window.addEventListener('resize', () => { if (roiCanvas.width) sizeRoiCanvas(); });

function getRoiPos(e) {
  const rect = roiCanvas.getBoundingClientRect();
  return { x: e.clientX - rect.left, y: e.clientY - rect.top };
}

function getRoiRect() {
  const dx = roiEnd.x - roiStart.x, dy = roiEnd.y - roiStart.y;
  let w = Math.abs(dx), h = Math.abs(dy);
  let x = dx < 0 ? roiStart.x - w : roiStart.x;
  let y = dy < 0 ? roiStart.y - h : roiStart.y;
  const cw = roiCanvas.width, ch = roiCanvas.height;
  if (x < 0) { w += x; x = 0; }
  if (y < 0) { h += y; y = 0; }
  if (x + w > cw) w = cw - x;
  if (y + h > ch) h = ch - y;
  return { x, y, w: Math.max(0, w), h: Math.max(0, h) };
}

function drawRoiCanvas() {
  roiCtx.clearRect(0, 0, roiCanvas.width, roiCanvas.height);
  if (roiActive || roiDragging) {
    const r = getRoiRect();
    if (r.w > 0 && r.h > 0) {
      roiCtx.fillStyle = 'rgba(255, 255, 255, 0.16)';
      roiCtx.fillRect(r.x, r.y, r.w, r.h);
      roiCtx.strokeStyle = '#ffffff';
      roiCtx.lineWidth = 2;
      roiCtx.setLineDash([6, 3]);
      roiCtx.strokeRect(r.x, r.y, r.w, r.h);
      roiCtx.setLineDash([]);
    }
  }
}

function updateRoiInfo() {
  const infoEl = document.getElementById('roiInfo');
  const clearBtn = document.getElementById('clearRoiBtn');
  if (roiNorm) {
    infoEl.textContent = `Selected: ${(roiNorm.w * 100).toFixed(1)}% × ${(roiNorm.h * 100).toFixed(1)}% of frame`;
    clearBtn.style.display = '';
  } else {
    infoEl.textContent = 'No box drawn. The whole frame is used.';
    clearBtn.style.display = 'none';
  }
}

function commitRoi() {
  const r = getRoiRect();
  if (r.w < 5 || r.h < 5) {
    roiActive = false;
    roiNorm = null;
  } else {
    roiActive = true;
    roiNorm = { x: r.x / roiCanvas.width, y: r.y / roiCanvas.height, w: r.w / roiCanvas.width, h: r.h / roiCanvas.height };
  }
  updateRoiInfo();
  drawRoiCanvas();
  scheduleFetchDiff();
}

roiCanvas.addEventListener('mousedown', e => {
  e.preventDefault();
  roiDragging = true;
  roiActive = false;
  roiNorm = null;
  roiStart = getRoiPos(e);
  roiEnd = roiStart;
  updateRoiInfo();
});
roiCanvas.addEventListener('mousemove', e => { if (roiDragging) { roiEnd = getRoiPos(e); drawRoiCanvas(); } });
roiCanvas.addEventListener('mouseup', e => { if (!roiDragging) return; roiEnd = getRoiPos(e); roiDragging = false; commitRoi(); });
roiCanvas.addEventListener('mouseleave', () => { if (roiDragging) { roiDragging = false; commitRoi(); } });
document.getElementById('clearRoiBtn').onclick = () => {
  roiActive = false;
  roiNorm = null;
  updateRoiInfo();
  drawRoiCanvas();
  scheduleFetchDiff();
};

// ===== Collapsible metadata cards =====
document.querySelectorAll('.card.collapsible').forEach(card => {
  const num = card.querySelector('.card-num');
  const key = 'bosVideoCollapse_' + (num ? num.textContent.trim() : '');
  try { if (localStorage.getItem(key) === 'open') card.classList.remove('collapsed'); } catch {}
  card.querySelector('.card-header').addEventListener('click', () => {
    card.classList.toggle('collapsed');
    try { localStorage.setItem(key, card.classList.contains('collapsed') ? 'closed' : 'open'); } catch {}
  });
});

// ===== Metadata field persistence (same storage key as Ref/Test mode) =====
const PERSISTED_FIELD_IDS = [
  'gasType', 'flowRate', 'plasmaStatus', 'plasmaCond',
  'camType', 'focusSetting', 'iso', 'shutter', 'aperture', 'nozDist', 'lighting', 'notes',
];
const PERSIST_KEY = 'bosFormFields';

function savePersistedFields() {
  const data = {};
  PERSISTED_FIELD_IDS.forEach(id => {
    const el = document.getElementById(id);
    if (el) data[id] = el.value;
  });
  try { localStorage.setItem(PERSIST_KEY, JSON.stringify(data)); } catch {}
}

function loadPersistedFields() {
  let data = {};
  try { data = JSON.parse(localStorage.getItem(PERSIST_KEY) || '{}'); } catch {}
  PERSISTED_FIELD_IDS.forEach(id => {
    const el = document.getElementById(id);
    if (el && data[id] != null) el.value = data[id];
  });
}

PERSISTED_FIELD_IDS.forEach(id => {
  const el = document.getElementById(id);
  if (el) {
    el.addEventListener('input', savePersistedFields);
    el.addEventListener('change', savePersistedFields);
  }
});
loadPersistedFields();

// ===== Export (diff video ZIP) =====
// Mirrors the server's frame cap.
const MAX_EXPORT_FRAMES = 400;

function computeAutoStep(start, end) {
  const total = end - start + 1;
  return Math.max(1, Math.ceil(total / MAX_EXPORT_FRAMES));
}

function updateExportEstimate() {
  const el = document.getElementById('exportEstimate');
  if (!frameCount) { el.textContent = ''; return; }
  const start = 0, end = frameCount - 1;
  const step = computeAutoStep(start, end);
  const n = Math.floor((end - start) / step) + 1;
  const outFps = Math.max(1, fps / step || 1);
  el.style.color = 'var(--muted)';
  el.textContent = step > 1
    ? `${n} of ${frameCount} frames will be rendered, every ${step}${step === 2 ? 'nd' : step === 3 ? 'rd' : 'th'} frame to stay under the ${MAX_EXPORT_FRAMES}-frame cap (~${(n / outFps).toFixed(1)}s of output video).`
    : `${n} frames will be rendered (~${(n / outFps).toFixed(1)}s of output video).`;
}

const sleep = ms => new Promise(r => setTimeout(r, ms));

function setProgress(pct) {
  document.getElementById('exportProgressFill').style.width = pct + '%';
  document.getElementById('exportProgressText').textContent = pct + '%';
}

let exportCancelled = false;
let activeJobId = null;

document.getElementById('exportCancelBtn').onclick = async () => {
  if (!activeJobId) return;
  exportCancelled = true;
  const cancelBtn = document.getElementById('exportCancelBtn');
  cancelBtn.disabled = true;
  cancelBtn.textContent = 'Cancelling…';
  try { await fetch(`/video/${videoId}/export_cancel/${activeJobId}`, { method: 'POST' }); } catch {}
};

document.getElementById('exportBtn').onclick = async () => {
  if (!videoId) return;
  const btn = document.getElementById('exportBtn');
  const cancelBtn = document.getElementById('exportCancelBtn');
  const statusEl = document.getElementById('exportStatus');
  const progressEl = document.getElementById('exportProgress');

  const includeColor = document.getElementById('exportColor').checked;
  const includeGray = document.getElementById('exportGray').checked;
  if (!includeColor && !includeGray) {
    statusEl.style.color = '#f0616d';
    statusEl.textContent = 'Pick at least one output: color or grayscale.';
    return;
  }

  exportCancelled = false;
  activeJobId = null;
  btn.disabled = true;
  document.getElementById('exportColor').disabled = true;
  document.getElementById('exportGray').disabled = true;
  cancelBtn.style.display = '';
  cancelBtn.disabled = false;
  cancelBtn.textContent = 'Cancel render';
  statusEl.style.color = 'var(--muted)';
  statusEl.textContent = '';
  progressEl.style.display = 'flex';
  setProgress(0);

  const start = 0, end = frameCount - 1;
  const step = computeAutoStep(start, end);

  const fd = new FormData();
  fd.append('ref_frame', refFrameIdx);
  fd.append('start_frame', start);
  fd.append('end_frame', end);
  fd.append('frame_step', step);
  fd.append('include_color', includeColor ? 'true' : 'false');
  fd.append('include_gray', includeGray ? 'true' : 'false');
  fd.append('colormap', document.getElementById('colormapSel').value);
  fd.append('gain', document.getElementById('gainSlider').value);
  fd.append('threshold', document.getElementById('threshSlider').value);
  fd.append('noise_floor', document.getElementById('floorSlider').value);
  fd.append('align', document.getElementById('alignToggle').checked ? 'true' : 'false');
  fd.append('denoise', document.getElementById('denoiseToggle').checked ? 'true' : 'false');
  if (roiNorm) {
    fd.append('roi_x', roiNorm.x.toFixed(6));
    fd.append('roi_y', roiNorm.y.toFixed(6));
    fd.append('roi_w', roiNorm.w.toFixed(6));
    fd.append('roi_h', roiNorm.h.toFixed(6));
  }

  // Experiment/camera metadata, logged into video_runs.csv.
  fd.append('gas_type', document.getElementById('gasType').value);
  fd.append('flow_rate', document.getElementById('flowRate').value);
  fd.append('plasma_status', document.getElementById('plasmaStatus').value);
  fd.append('plasma_condition', document.getElementById('plasmaCond').value);
  fd.append('CamType', document.getElementById('camType').value);
  fd.append('Focus', document.getElementById('focusSetting').value);
  fd.append('Iso', document.getElementById('iso').value);
  fd.append('Shutter', document.getElementById('shutter').value);
  fd.append('Aperture', document.getElementById('aperture').value);
  fd.append('NozDist', document.getElementById('nozDist').value);
  fd.append('Light', document.getElementById('lighting').value);
  fd.append('Notes', document.getElementById('notes').value);

  try {
    // 1. Start the render job.
    const startRes = await fetch(`/video/${videoId}/export_start`, { method: 'POST', body: fd });
    if (!startRes.ok) {
      const err = await startRes.json().catch(() => ({}));
      throw new Error(err.detail || `Server error (${startRes.status})`);
    }
    const { job_id, total } = await startRes.json();
    activeJobId = job_id;
    statusEl.textContent = `Rendering ${total} frames…`;

    // 2. Poll progress until done, cancelled, or error.
    while (true) {
      await sleep(400);
      if (exportCancelled) { statusEl.textContent = 'Render cancelled.'; return; }
      const stRes = await fetch(`/video/${videoId}/export_status/${job_id}`);
      if (!stRes.ok) {
        if (exportCancelled) { statusEl.textContent = 'Render cancelled.'; return; }
        throw new Error('Lost track of the render job.');
      }
      const st = await stRes.json();
      if (st.error) throw new Error(st.error);
      const pct = st.total ? Math.round((st.progress / st.total) * 100) : 0;
      setProgress(st.done ? 100 : pct);
      if (st.ready) break;
    }

    // 3. Download the finished ZIP.
    statusEl.textContent = 'Packaging ZIP…';
    const dlRes = await fetch(`/video/${videoId}/export_download/${job_id}`);
    if (!dlRes.ok) {
      const err = await dlRes.json().catch(() => ({}));
      throw new Error(err.detail || `Server error (${dlRes.status})`);
    }
    const blob = await dlRes.blob();
    const cd = dlRes.headers.get('Content-Disposition') || '';
    const match = /filename="([^"]+)"/.exec(cd);
    const filename = match ? match[1] : 'bos_video_diff.zip';
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
    statusEl.style.color = 'var(--muted)';
    statusEl.textContent = 'Done. Check your downloads.';
  } catch (err) {
    if (exportCancelled) {
      statusEl.style.color = 'var(--muted)';
      statusEl.textContent = 'Render cancelled.';
    } else {
      statusEl.style.color = '#f0616d';
      statusEl.textContent = 'Export failed: ' + err.message;
    }
  } finally {
    btn.disabled = false;
    document.getElementById('exportColor').disabled = false;
    document.getElementById('exportGray').disabled = false;
    cancelBtn.style.display = 'none';
    activeJobId = null;
    setTimeout(() => { progressEl.style.display = 'none'; }, 1200);
  }
};

// User guide popup + tabs
(function () {
  const openBtn = document.getElementById('captureGuideOpen');
  const closeBtn = document.getElementById('captureGuideClose');
  const modal = document.getElementById('captureGuideModal');
  if (!openBtn || !closeBtn || !modal) return;
  const open = () => modal.classList.add('open');
  const close = () => modal.classList.remove('open');
  openBtn.addEventListener('click', open);
  closeBtn.addEventListener('click', close);
  modal.addEventListener('click', (e) => { if (e.target === modal) close(); });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && modal.classList.contains('open')) close();
  });

  const tabs = modal.querySelectorAll('.cg-tab');
  const panels = modal.querySelectorAll('.cg-tab-panel');
  const body = modal.querySelector('.cg-body');
  tabs.forEach(tab => tab.addEventListener('click', () => {
    tabs.forEach(t => t.classList.toggle('active', t === tab));
    panels.forEach(p => { p.style.display = p.dataset.panel === tab.dataset.tab ? '' : 'none'; });
    if (body) body.scrollTop = 0;
  }));
})();
