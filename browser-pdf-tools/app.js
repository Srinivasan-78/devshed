let PDFDocument, degrees, rgb, StandardFonts;
function initLibraries() {
  if (typeof PDFLib !== 'undefined' && !PDFDocument) {
    ({ PDFDocument, degrees, rgb, StandardFonts } = PDFLib);
  }
  if (typeof pdfjsLib !== 'undefined' && pdfjsLib.GlobalWorkerOptions) {
    pdfjsLib.GlobalWorkerOptions.workerSrc = "https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.worker.min.js";
  }
}
initLibraries();

async function openPdfJsDoc(bytes) {
  if (typeof pdfjsLib === 'undefined') {
    throw new Error('PDF.js library failed to load. Please reload the page.');
  }
  try {
    return await pdfjsLib.getDocument({ data: bytes.slice(0), isEvalSupported: false }).promise;
  } catch (err) {
    const msg = err && err.message ? err.message : '';
    if (/worker|security|network|importScripts|script/i.test(msg)) {
      return await pdfjsLib.getDocument({ data: bytes.slice(0), disableWorker: true, isEvalSupported: false }).promise;
    }
    throw err;
  }
}

const BACKEND_STORAGE_KEY = "devshed-pdf-backend-url";
function getBackendUrl() {
  try {
    const raw = (localStorage.getItem(BACKEND_STORAGE_KEY) || "").trim();
    if (!raw) return "";
    const parsed = new URL(raw);
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return "";
    return parsed.origin + parsed.pathname.replace(/\/+$/, "");
  } catch (e) {
    return "";
  }
}

// Plain http to a remote host exposes the uploaded PDF on the network.
function isInsecureBackendUrl(url) {
  const { protocol, hostname } = new URL(url);
  return protocol !== 'https:' && !['localhost', '127.0.0.1', '[::1]'].includes(hostname);
}

function getScrollBehavior() {
  return window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth';
}

const themeBtn = document.getElementById('theme-toggle');
if (themeBtn) {
  themeBtn.addEventListener('click', () => {
    if (window.DevShedTheme) window.DevShedTheme.toggleTheme();
  });
}

const $ = id => document.getElementById(id);

function openTextInputDialog({ title, label, placeholder = '', defaultValue = '', allowEmpty = false }) {
  const dlg = $('inputDialog');
  const form = $('inputDialogForm');
  const titleEl = $('inputDialogTitle');
  const labelEl = $('inputDialogLabel');
  const field = $('inputDialogField');
  const cancelBtn = $('inputDialogCancel');
  if (!dlg || !form || !field || typeof dlg.showModal !== 'function') {
    // No <dialog> support: fall back to the native blocking prompt.
    const val = window.prompt(label || title || 'Value', defaultValue);
    return Promise.resolve(val === null || (!allowEmpty && !val.trim()) ? null : val);
  }
  const prevFocus = document.activeElement;
  titleEl.textContent = title || 'Enter value';
  labelEl.textContent = label || 'Value';
  field.placeholder = placeholder;
  field.value = defaultValue;
  field.required = !allowEmpty;

  return new Promise((resolve) => {
    let settled = false;
    const finish = (val) => {
      if (settled) return;
      settled = true;
      form.removeEventListener('submit', onSubmit);
      cancelBtn.removeEventListener('click', onCancel);
      dlg.removeEventListener('cancel', onCancel);
      dlg.removeEventListener('close', onClose);
      if (dlg.open) dlg.close();
      if (prevFocus && typeof prevFocus.focus === 'function' && prevFocus.isConnected) {
        prevFocus.focus({ preventScroll: true });
      }
      resolve(val);
    };
    const onSubmit = (e) => {
      e.preventDefault();
      const val = field.value;
      if (!allowEmpty && !val.trim()) {
        field.focus();
        return;
      }
      finish(val);
    };
    const onCancel = (e) => {
      if (e && e.type === 'cancel') e.preventDefault();
      finish(null);
    };
    const onClose = () => finish(null);

    form.addEventListener('submit', onSubmit);
    cancelBtn.addEventListener('click', onCancel);
    dlg.addEventListener('cancel', onCancel);
    dlg.addEventListener('close', onClose);
    dlg.showModal();
    field.focus();
    field.select();
  });
}

const TOOLS = [
  { id:'merge',    num:'01 // Combine',   name:'Merge PDF',        desc:'Combine multiple PDFs in order',       multi:true },
  { id:'split',    num:'02 // Split',     name:'Split PDF',        desc:'Export each page as its own file',     multi:false },
  { id:'remove',   num:'03 // Remove',    name:'Remove Pages',     desc:"Delete pages you don't need",          multi:false },
  { id:'extract',  num:'04 // Extract',   name:'Extract Pages',    desc:'Keep only selected pages',             multi:false },
  { id:'reorder',  num:'05 // Reorder',   name:'Reorder Pages',    desc:'Drag pages into a new order',          multi:false },
  { id:'rotate',   num:'06 // Rotate',    name:'Rotate PDF',       desc:'Rotate one or all pages by 90°',       multi:false },
  { id:'numbers',  num:'07 // Number',    name:'Add Page Numbers', desc:'Stamp page numbers at the bottom',     multi:false },
  { id:'text',      num:'08 // Annotate',  name:'Add Text',         desc:'Click any page to add new text',       multi:false },
  { id:'edit',      num:'09 // Backend',   name:'Edit Text',        desc:'Change existing text on a page',       multi:false },
  { id:'watermark', num:'10 // Watermark', name:'Watermark PDF',    desc:'Stamp a diagonal text watermark on all pages', multi:false },
  { id:'redact',     num:'11 // Redact',     name:'Redact Box',       desc:'Draw black redaction boxes on a page locally', multi:false },
  { id:'export-png', num:'12 // Export PNG', name:'PDF to PNG',       desc:'Render pages at 2× scale to PNGs in a .zip', multi:false },
  { id:'img-to-pdf', num:'13 // Images',     name:'Images to PDF',    desc:'Combine PNG, JPG, or WebP images into a PDF', multi:true, accept:'image/png,image/jpeg,image/webp,.png,.jpg,.jpeg,.webp' },
  { id:'signature',  num:'14 // Sign',       name:'Signature & Stamp', desc:'Draw a signature or text stamp and place it on any page', multi:false },
  { id:'metadata',   num:'15 // Privacy',    name:'Metadata & Scrub', desc:'Inspect PDF metadata and scrub hidden fields before downloading', multi:false },
  { id:'seal',       num:'16 // Seal',       name:'Tamper Seal & Verify', desc:'Stamp a zero-upload SHA-256 cryptographic seal or verify an existing PDF seal', multi:false },
];

let state = {};
let thumbsRenderId = 0; // bumped to cancel a renderThumbs() that is still running
let editRequestId = 0;  // bumped to ignore stale /api/inspect responses

function resetState(){
  thumbsRenderId++;
  editRequestId++;
  if (state && state.lastBlobUrl) {
    const staleUrl = state.lastBlobUrl;
    setTimeout(() => URL.revokeObjectURL(staleUrl), 5000);
  }
  state = { tool:null, files:[], fileBytes:[], pdfDoc:null, rawPdfBytes:null, cachedPdfBytes:null, pdfDocDirty:false, pageOrder:[], removedSet:new Set(), keepSet:new Set(), rotationDelta:{}, texts:{}, edits:{}, redactions:{}, signatures:{}, activeSignaturePos:null, sigPadDirty:false, metadata:null, metadataScrubbed:false, watermarkText:'CONFIDENTIAL', watermarkOpacity:0.25, activeRedactPos:null, lastBlobUrl:null };
}
resetState();

function showScreen(id){
  document.querySelectorAll('.screen').forEach(s=>s.classList.remove('active'));
  const screen = $(id);
  screen.classList.add('active');
  $('backBtn').classList.toggle('show', id!=='screen-home');
  if ($('pdfLede')) {
    $('pdfLede').textContent = (id !== 'screen-home' && state.tool)
      ? state.tool.desc
      : 'Merge, split, rotate, number, and rearrange PDFs entirely in your browser — files never leave your device.';
  }
  const focusTarget =
    id === 'screen-upload' ? $('chooseFileBtn') :
    id === 'screen-workspace' ? ($('workspaceToolbar').querySelector('button') || $('processBtn')) :
    id === 'screen-result' ? $('downloadBtn') :
    $('toolGrid').querySelector('.tool-card');
  if (focusTarget && typeof focusTarget.focus === 'function') {
    focusTarget.focus({ preventScroll: true });
  }
}

// ---------- Home ----------
function buildHome(){
  const grid = $('toolGrid');
  grid.innerHTML='';
  TOOLS.forEach(t=>{
    const card = document.createElement('button');
    card.type = 'button';
    const needsBackend = (t.id === 'edit' && !getBackendUrl());
    card.className = 'tool-card';
    card.innerHTML = `<div class="tag">${t.num}</div><div class="name">${t.name}</div><div class="desc">${needsBackend ? 'Requires the main.py backend — set its URL after choosing a file' : t.desc}</div>`;
    card.addEventListener('click', ()=> openTool(t.id));
    grid.appendChild(card);
  });
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', () => {
    initLibraries();
    buildHome();
  });
} else {
  initLibraries();
  buildHome();
}

$('backBtn').addEventListener('click', ()=>{ resetState(); $('pageTitle').textContent='Browser PDF Tools'; buildHome(); showScreen('screen-home'); });

function openTool(id){
  resetState();
  state.tool = TOOLS.find(t=>t.id===id);
  const isImgTool = state.tool.id === 'img-to-pdf';
  $('pageTitle').textContent = state.tool.name;
  $('fileInput').multiple = !!state.tool.multi;
  $('fileInput').accept = state.tool.accept || 'application/pdf';
  $('fileInput').value = '';
  if ($('dropTitle')) {
    $('dropTitle').textContent = isImgTool ? 'Drop image file(s) here' : 'Drop PDF file(s) here';
  }
  $('dropzoneLabel').textContent = isImgTool
    ? 'Select one or more PNG, JPG, or WebP images to combine locally.'
    : (state.tool.multi ? 'Select 2 or more PDF files to combine locally.' : 'Select a PDF file to process locally in your browser.');
  if ($('chooseFileBtn')) {
    $('chooseFileBtn').textContent = isImgTool
      ? 'Choose image files'
      : (state.tool.multi ? 'Choose PDF files' : 'Choose PDF file');
  }
  $('uploadStatus').textContent = '';
  showScreen('screen-upload');
}

// ---------- Upload ----------
const dropzone = $('dropzone');
dropzone.addEventListener('click', (e)=> {
  if (e.target !== $('fileInput')) $('fileInput').click();
});
['dragenter','dragover'].forEach(ev=> dropzone.addEventListener(ev, e=>{e.preventDefault(); dropzone.classList.add('drag');}));
['dragleave','drop'].forEach(ev=> dropzone.addEventListener(ev, e=>{e.preventDefault(); dropzone.classList.remove('drag');}));
dropzone.addEventListener('drop', e=> {
  const dropped = [...e.dataTransfer.files];
  if (state.tool && state.tool.id === 'img-to-pdf') {
    const imgs = dropped.filter(f =>
      ['image/png','image/jpeg','image/webp'].includes(f.type) ||
      /\.(png|jpe?g|webp)$/i.test(f.name)
    );
    if (!imgs.length) {
      $('uploadStatus').textContent = dropped.length ? 'No supported images found in drop. Please drop .png, .jpg, or .webp files.' : '';
      return;
    }
    handleFiles(imgs);
    return;
  }
  const pdfs = dropped.filter(f=>f.type==='application/pdf'||f.type==='application/x-pdf'||f.name.toLowerCase().endsWith('.pdf'));
  if (!pdfs.length) {
    $('uploadStatus').textContent = dropped.length ? 'No PDF files found in drop. Please drop .pdf files.' : '';
    return;
  }
  handleFiles(pdfs);
});
$('fileInput').addEventListener('change', e=> handleFiles([...e.target.files]));

async function handleFiles(files){
  initLibraries();
  if (!files.length) return;
  if (typeof PDFLib === 'undefined' || !PDFDocument) {
    $('uploadStatus').textContent = 'PDF library failed to load. Please check your connection and reload the page.';
    return;
  }
  if (!state.tool.multi) files = files.slice(0,1);
  state.files = files;
  $('uploadStatus').textContent = `Loading ${files.length} file(s)...`;
  try{
    if (state.tool.multi){
      state.fileBytes = await Promise.all(files.map(f=>f.arrayBuffer()));
    } else {
      const bytes = await files[0].arrayBuffer();
      state.rawPdfBytes = new Uint8Array(bytes);
      state.cachedPdfBytes = state.rawPdfBytes;
      state.pdfDocDirty = false;
      state.pdfDoc = await PDFDocument.load(bytes);
      state.pageOrder = state.pdfDoc.getPages().map((_,i)=>i);
    }
    await enterWorkspace();
  } catch(err){
    showScreen('screen-upload');
    $('uploadStatus').textContent = 'Could not read that file: ' + err.message;
  }
}

// ---------- Workspace ----------
async function enterWorkspace(){
  showScreen('screen-workspace');
  $('workspaceStatus').textContent = '';
  const loadedBytes = state.rawPdfBytes ? state.rawPdfBytes.length : state.fileBytes.reduce((sum, b) => sum + b.byteLength, 0);
  const loadedPages = state.pdfDoc ? state.pdfDoc.getPageCount() : 0;
  if (loadedBytes > 100 * 1024 * 1024 || loadedPages > 300) {
    $('workspaceStatus').textContent = `Large file (${Math.round(loadedBytes / 1048576)} MB${loadedPages ? `, ${loadedPages} pages` : ''}): processing may be slow or run out of browser memory.`;
  }
  $('thumbs').innerHTML = '';
  $('fileList').classList.add('hidden');
  $('editorCanvasWrap').classList.add('hidden');
  if ($('signaturePanel')) $('signaturePanel').classList.add('hidden');
  if ($('metadataPanel')) $('metadataPanel').classList.add('hidden');
  if ($('sealPanel')) $('sealPanel').classList.add('hidden');
  const editorCanvas = $('editorCanvas');
  editorCanvas.classList.remove('redact-mode');
  editorCanvas.onclick = null;
  editorCanvas.onpointerdown = null;
  editorCanvas.onpointermove = null;
  editorCanvas.onpointerup = null;
  editorCanvas.onpointercancel = null;
  $('processBtn').textContent = 'Process';
  const toolbar = $('workspaceToolbar');
  toolbar.innerHTML = '';

  if (state.tool.id === 'merge' || state.tool.id === 'img-to-pdf'){
    buildFileList();
    return;
  }

  if (state.tool.id === 'metadata'){
    renderMetadataPanel();
    return;
  }

  if (state.tool.id === 'seal'){
    $('processBtn').textContent = 'Stamp Seal & Download';
    renderSealPanel();
    return;
  }

  if ((state.tool.id === 'extract' || state.tool.id === 'export-png') && state.keepSet.size === 0){
    state.pageOrder.forEach(i=> state.keepSet.add(i)); // default: keep all until user deselects
  }
  await renderThumbs();

  if (state.tool.id === 'rotate'){
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className='btn secondary small'; btn.textContent='Rotate all 90°';
    btn.onclick = ()=>{
      state.pageOrder.forEach(i=> state.rotationDelta[i]=((state.rotationDelta[i]||0)+90)%360);
      document.querySelectorAll('#thumbs .thumb').forEach((card, pos)=>{
        const origIdx = state.pageOrder[pos];
        const delta = state.rotationDelta[origIdx] || 0;
        const c = card.querySelector('canvas');
        if (c) c.style.transform = delta ? `rotate(${delta}deg)` : '';
        const lbl = card.querySelector('.idx');
        if (lbl) lbl.textContent = delta ? `Page ${pos+1} (+${delta}°)` : `Page ${pos+1}`;
      });
    };
    toolbar.appendChild(btn);
  }
  if (state.tool.id === 'text'){
    const hint = document.createElement('span');
    hint.className='status'; hint.textContent = 'Click a thumbnail to open it and add new text.';
    toolbar.appendChild(hint);
  }
  if (state.tool.id === 'edit'){
    const hint = document.createElement('span');
    hint.className='status';
    const currentUrl = getBackendUrl();
    hint.textContent = currentUrl
      ? `Backend: ${currentUrl} — click a thumbnail, then click existing text to edit.`
      : 'Edit Text needs a local/self-hosted FastAPI backend (browser-pdf-tools/main.py).';
    if (currentUrl && isInsecureBackendUrl(currentUrl)) {
      hint.textContent += ' Warning: this backend is not HTTPS and not localhost, so your PDF travels unencrypted.';
    }
    const cfgBtn = document.createElement('button');
    cfgBtn.id = 'backendCfgBtn';
    cfgBtn.className = 'btn secondary small';
    cfgBtn.type = 'button';
    cfgBtn.textContent = currentUrl ? 'Change Backend URL' : 'Set Backend URL';
    cfgBtn.onclick = async () => {
      const next = await openTextInputDialog({
        title: 'PDF Backend URL',
        label: 'Enter PDF backend URL (e.g. http://localhost:8000), or leave empty to clear',
        placeholder: 'http://localhost:8000',
        defaultValue: getBackendUrl(),
        allowEmpty: true,
      });
      if (next === null) return;
      const trimmed = next.trim();
      if (trimmed) {
        let parsed;
        try {
          parsed = new URL(trimmed);
        } catch (e) {
          $('workspaceStatus').textContent = 'Invalid backend URL. Enter a valid http:// or https:// URL.';
          return;
        }
        if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
          $('workspaceStatus').textContent = 'Invalid backend URL protocol. Only http: and https: are supported.';
          return;
        }
        try {
          localStorage.setItem(BACKEND_STORAGE_KEY, (parsed.origin + parsed.pathname).replace(/\/+$/, ''));
        } catch (e) {}
      } else {
        try {
          localStorage.removeItem(BACKEND_STORAGE_KEY);
        } catch (e) {}
      }
      try {
        await enterWorkspace();
      } finally {
        // The rebuild removed the old button; return focus to its replacement (even if thumbnails failed).
        const newCfgBtn = $('backendCfgBtn');
        if (newCfgBtn) newCfgBtn.focus({ preventScroll: true });
      }
    };
    toolbar.append(hint, cfgBtn);
  }
  if (state.tool.id === 'remove' || state.tool.id === 'extract' || state.tool.id === 'export-png'){
    const isRemove = state.tool.id === 'remove';
    const hint = document.createElement('span');
    hint.className='status';
    hint.style.marginTop = '0';
    hint.textContent = isRemove
      ? 'Click pages to mark for removal, or enter a range.'
      : 'Click pages to select (all selected by default), or enter a range.';

    const rangeLabel = document.createElement('label');
    rangeLabel.className = 'tool-control';
    rangeLabel.setAttribute('for', 'pageRangeInput');
    rangeLabel.textContent = 'Pages';
    const rangeInput = document.createElement('input');
    rangeInput.id = 'pageRangeInput';
    rangeInput.type = 'text';
    rangeInput.placeholder = 'e.g. 1-3, 5';
    rangeInput.setAttribute('aria-label', 'Page range, for example 1-3, 5');
    rangeLabel.appendChild(rangeInput);

    const syncSelectionCards = () => {
      document.querySelectorAll('#thumbs .thumb').forEach((card, pos) => {
        const origIdx = state.pageOrder[pos];
        const mark = card.querySelector('.mark');
        if (isRemove) {
          const active = state.removedSet.has(origIdx);
          card.classList.toggle('removed', active);
          if (mark) mark.textContent = active ? '✕' : '';
          card.setAttribute('aria-pressed', String(active));
        } else {
          const active = state.keepSet.has(origIdx);
          if (mark) mark.textContent = active ? '✓' : '';
          card.setAttribute('aria-pressed', String(active));
        }
      });
    };

    const applyRange = () => {
      const indices = parsePageRange(rangeInput.value, state.pageOrder.length);
      if (!indices) {
        $('workspaceStatus').textContent = `Enter a valid page range between 1 and ${state.pageOrder.length} (e.g. 1-3, 5).`;
        return;
      }
      const targetSet = isRemove ? state.removedSet : state.keepSet;
      targetSet.clear();
      indices.forEach(pos => targetSet.add(state.pageOrder[pos]));
      syncSelectionCards();
      $('workspaceStatus').textContent = isRemove
        ? `Marked ${targetSet.size} page(s) for removal.`
        : `Selected ${targetSet.size} of ${state.pageOrder.length} page(s).`;
    };

    rangeInput.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        applyRange();
      }
    });

    const applyBtn = document.createElement('button');
    applyBtn.type = 'button';
    applyBtn.className = 'btn secondary small';
    applyBtn.textContent = 'Select range';
    applyBtn.addEventListener('click', applyRange);

    const allBtn = document.createElement('button');
    allBtn.type = 'button';
    allBtn.className = 'btn secondary small';
    allBtn.textContent = 'All';
    allBtn.setAttribute('aria-label', 'Select all pages');
    allBtn.addEventListener('click', () => {
      const targetSet = isRemove ? state.removedSet : state.keepSet;
      state.pageOrder.forEach(origIdx => targetSet.add(origIdx));
      syncSelectionCards();
      $('workspaceStatus').textContent = isRemove
        ? `Marked all ${targetSet.size} page(s) for removal.`
        : `Selected all ${targetSet.size} page(s).`;
    });

    const noneBtn = document.createElement('button');
    noneBtn.type = 'button';
    noneBtn.className = 'btn secondary small';
    noneBtn.textContent = 'None';
    noneBtn.setAttribute('aria-label', 'Clear page selection');
    noneBtn.addEventListener('click', () => {
      const targetSet = isRemove ? state.removedSet : state.keepSet;
      targetSet.clear();
      syncSelectionCards();
      $('workspaceStatus').textContent = 'Selection cleared.';
    });

    toolbar.append(hint, rangeLabel, applyBtn, allBtn, noneBtn);
  }
  if (state.tool.id === 'watermark'){
    const textWrap = document.createElement('label');
    textWrap.className = 'tool-control';
    textWrap.setAttribute('for', 'watermarkText');
    textWrap.textContent = 'Text';
    const textInput = document.createElement('input');
    textInput.id = 'watermarkText';
    textInput.type = 'text';
    textInput.value = state.watermarkText;
    textInput.setAttribute('aria-label', 'Watermark text');
    textInput.addEventListener('input', ()=>{ state.watermarkText = textInput.value; });
    textWrap.appendChild(textInput);

    const opWrap = document.createElement('label');
    opWrap.className = 'tool-control';
    opWrap.setAttribute('for', 'watermarkOpacity');
    opWrap.textContent = 'Opacity';
    const opInput = document.createElement('input');
    opInput.id = 'watermarkOpacity';
    opInput.type = 'range';
    opInput.min = '0.05';
    opInput.max = '0.9';
    opInput.step = '0.05';
    opInput.value = String(state.watermarkOpacity);
    opInput.setAttribute('aria-label', 'Watermark opacity');
    const opVal = document.createElement('span');
    opVal.id = 'watermarkOpacityVal';
    opVal.className = 'status';
    opVal.style.marginTop = '0';
    opVal.textContent = `${Math.round(state.watermarkOpacity * 100)}%`;
    opInput.addEventListener('input', ()=>{
      state.watermarkOpacity = parseFloat(opInput.value) || 0.25;
      opVal.textContent = `${Math.round(state.watermarkOpacity * 100)}%`;
    });
    opWrap.append(opInput, opVal);

    toolbar.append(textWrap, opWrap);
  }
  if (state.tool.id === 'redact'){
    const hint = document.createElement('span');
    hint.className = 'status';
    hint.style.marginTop = '0';
    hint.textContent = 'Click a page thumbnail, then drag to draw a black box or enter coordinates (pt).';

    const undoBtn = document.createElement('button');
    undoBtn.type = 'button';
    undoBtn.className = 'btn secondary small';
    undoBtn.textContent = 'Undo box';
    undoBtn.setAttribute('aria-label', 'Undo last redaction box on current page');
    undoBtn.addEventListener('click', ()=>{
      if (state.activeRedactPos === null) return;
      const origIdx = state.pageOrder[state.activeRedactPos];
      const list = state.redactions[origIdx];
      if (list && list.length){
        list.pop();
        openRedactEditor(state.activeRedactPos);
      }
    });

    const clearBtn = document.createElement('button');
    clearBtn.type = 'button';
    clearBtn.className = 'btn secondary small';
    clearBtn.textContent = 'Clear page';
    clearBtn.setAttribute('aria-label', 'Clear all redaction boxes on current page');
    clearBtn.addEventListener('click', ()=>{
      if (state.activeRedactPos === null) return;
      const origIdx = state.pageOrder[state.activeRedactPos];
      state.redactions[origIdx] = [];
      openRedactEditor(state.activeRedactPos);
    });

    const makeNumField = (id, label, defaultVal) => {
      const wrap = document.createElement('label');
      wrap.className = 'tool-control';
      wrap.setAttribute('for', id);
      wrap.textContent = label;
      const inp = document.createElement('input');
      inp.id = id;
      inp.type = 'number';
      inp.min = '0';
      inp.step = '1';
      inp.value = String(defaultVal);
      inp.setAttribute('aria-label', `Redaction box ${label} in points`);
      wrap.appendChild(inp);
      return { wrap, inp };
    };
    const fX = makeNumField('redactX', 'X', 72);
    const fY = makeNumField('redactY', 'Y', 72);
    const fW = makeNumField('redactW', 'W', 180);
    const fH = makeNumField('redactH', 'H', 36);

    const addBoxBtn = document.createElement('button');
    addBoxBtn.type = 'button';
    addBoxBtn.className = 'btn secondary small';
    addBoxBtn.textContent = 'Add box';
    addBoxBtn.setAttribute('aria-label', 'Add redaction box at specified coordinates');
    addBoxBtn.addEventListener('click', ()=>{
      if (state.activeRedactPos === null) {
        $('workspaceStatus').textContent = 'Select a page thumbnail first.';
        return;
      }
      const xPt = parseFloat(fX.inp.value);
      const yPt = parseFloat(fY.inp.value);
      const wPt = parseFloat(fW.inp.value);
      const hPt = parseFloat(fH.inp.value);
      if ([xPt, yPt, wPt, hPt].some(v => !Number.isFinite(v)) || wPt <= 0 || hPt <= 0) {
        $('workspaceStatus').textContent = 'Enter valid non-negative X/Y and positive W/H values.';
        return;
      }
      const origIdx = state.pageOrder[state.activeRedactPos];
      if (!state.redactions[origIdx]) state.redactions[origIdx] = [];
      const scale = 1.4;
      state.redactions[origIdx].push({
        x: xPt * scale,
        y: yPt * scale,
        width: wPt * scale,
        height: hPt * scale,
        scale,
      });
      openRedactEditor(state.activeRedactPos);
    });

    const scanPiiBtn = document.createElement('button');
    scanPiiBtn.type = 'button';
    scanPiiBtn.id = 'scanPiiBtn';
    scanPiiBtn.className = 'btn secondary small';
    scanPiiBtn.textContent = 'Scan Page for PII & Secrets';
    scanPiiBtn.setAttribute('aria-label', 'Scan current page text for PII and secrets and add redaction boxes');
    scanPiiBtn.addEventListener('click', () => scanPageForPiiAndSecrets());

    toolbar.append(hint, scanPiiBtn, undoBtn, clearBtn, fX.wrap, fY.wrap, fW.wrap, fH.wrap, addBoxBtn);
  }
  if (state.tool.id === 'signature'){
    $('signaturePanel').classList.remove('hidden');
    initSignaturePad();
    const hint = document.createElement('span');
    hint.className = 'status';
    hint.style.marginTop = '0';
    hint.textContent = 'Draw a signature (or enter text stamp), click a page thumbnail, then click the page to stamp.';

    const undoBtn = document.createElement('button');
    undoBtn.type = 'button';
    undoBtn.className = 'btn secondary small';
    undoBtn.textContent = 'Undo stamp';
    undoBtn.setAttribute('aria-label', 'Undo last signature stamp on current page');
    undoBtn.addEventListener('click', ()=>{
      if (state.activeSignaturePos === null) return;
      const origIdx = state.pageOrder[state.activeSignaturePos];
      const list = state.signatures[origIdx];
      if (list && list.length){
        list.pop();
        openSignatureEditor(state.activeSignaturePos);
      }
    });

    const clearBtn = document.createElement('button');
    clearBtn.type = 'button';
    clearBtn.className = 'btn secondary small';
    clearBtn.textContent = 'Clear page';
    clearBtn.setAttribute('aria-label', 'Clear all signature stamps on current page');
    clearBtn.addEventListener('click', ()=>{
      if (state.activeSignaturePos === null) return;
      const origIdx = state.pageOrder[state.activeSignaturePos];
      state.signatures[origIdx] = [];
      openSignatureEditor(state.activeSignaturePos);
    });

    toolbar.append(hint, undoBtn, clearBtn);
  }
}

// --- Merge: file list with drag and keyboard reorder ---
function buildFileList(){
  const list = $('fileList');
  list.classList.remove('hidden');
  list.innerHTML = '';
  state.files.forEach((f,i)=>{
    const li = document.createElement('li');
    li.draggable = true;
    li.dataset.pos = i;
    // textContent, not innerHTML: a filename is attacker-controlled input.
    // A file named `<img src=x onerror=...>.pdf` would otherwise run as script
    // in this page, which is exactly the thing "your file never leaves the
    // browser" is supposed to rule out.
    const nameEl = document.createElement('span');
    nameEl.textContent = f.name;
    const actionsEl = document.createElement('span');
    actionsEl.className = 'file-actions';
    const hintEl = document.createElement('span');
    hintEl.style.color = 'var(--c-mute)';
    hintEl.style.fontSize = '12px';
    hintEl.textContent = 'drag to reorder';

    const moveFile = (from, to) => {
      const f2 = state.files.splice(from,1)[0]; state.files.splice(to,0,f2);
      const b2 = state.fileBytes.splice(from,1)[0]; state.fileBytes.splice(to,0,b2);
      buildFileList();
    };

    const upBtn = document.createElement('button');
    upBtn.type = 'button';
    upBtn.className = 'btn small secondary';
    upBtn.textContent = '↑';
    upBtn.setAttribute('aria-label', `Move ${f.name} up`);
    upBtn.disabled = (i === 0);
    upBtn.addEventListener('click', ()=> moveFile(i, i - 1));

    const downBtn = document.createElement('button');
    downBtn.type = 'button';
    downBtn.className = 'btn small secondary';
    downBtn.textContent = '↓';
    downBtn.setAttribute('aria-label', `Move ${f.name} down`);
    downBtn.disabled = (i === state.files.length - 1);
    downBtn.addEventListener('click', ()=> moveFile(i, i + 1));

    actionsEl.append(hintEl, upBtn, downBtn);
    li.append(nameEl, actionsEl);
    li.addEventListener('dragstart', ()=> li.classList.add('dragging'));
    li.addEventListener('dragend', ()=> li.classList.remove('dragging'));
    li.addEventListener('dragover', e=> e.preventDefault());
    li.addEventListener('drop', e=>{
      e.preventDefault();
      const dragEl = list.querySelector('.dragging');
      if (!dragEl) return;
      const from = parseInt(dragEl.dataset.pos);
      const to = i;
      if (from===to) return;
      moveFile(from, to);
    });
    list.appendChild(li);
  });
}

function parsePageRange(raw, totalPages){
  const trimmed = (raw || '').trim();
  if (!trimmed) return null;
  const indices = new Set();
  for (const part of trimmed.split(',')) {
    const token = part.trim();
    if (!token) return null;
    const rangeMatch = token.match(/^(\d+)\s*-\s*(\d+)$/);
    if (rangeMatch) {
      let start = parseInt(rangeMatch[1], 10);
      let end = parseInt(rangeMatch[2], 10);
      if (start < 1 || end < 1 || start > totalPages || end > totalPages) return null;
      if (start > end) [start, end] = [end, start];
      for (let p = start; p <= end; p++) indices.add(p - 1);
      continue;
    }
    if (/^\d+$/.test(token)) {
      const p = parseInt(token, 10);
      if (p < 1 || p > totalPages) return null;
      indices.add(p - 1);
      continue;
    }
    return null;
  }
  return indices.size ? [...indices].sort((a, b) => a - b) : null;
}

async function getPdfBytesForRender(){
  if (!state.cachedPdfBytes || state.pdfDocDirty) {
    state.cachedPdfBytes = await state.pdfDoc.save();
    state.pdfDocDirty = false;
  }
  return state.cachedPdfBytes.slice();
}

// --- thumbnail grid for single-file tools ---
async function renderThumbs(){
  const renderId = ++thumbsRenderId;
  const wrap = $('thumbs');
  wrap.innerHTML = '';
  const bytes = await getPdfBytesForRender();
  const pjsDoc = await openPdfJsDoc(bytes);

  // Pre-create ordered slots so concurrent workers can populate cards progressively in page order.
  const slots = state.pageOrder.map(() => {
    const slot = document.createElement('div');
    slot.className = 'thumb thumb-loading';
    wrap.appendChild(slot);
    return slot;
  });

  const buildThumbCard = async (pos) => {
    if (renderId !== thumbsRenderId) return;
    const origIdx = state.pageOrder[pos];
    const pjsPage = await pjsDoc.getPage(origIdx + 1);
    try {
      const delta = state.rotationDelta[origIdx] || 0;
      const viewport = pjsPage.getViewport({ scale: 0.4, rotation: pjsPage.rotate });
      const canvas = document.createElement('canvas');
      canvas.width = viewport.width; canvas.height = viewport.height;
      await pjsPage.render({canvasContext:canvas.getContext('2d'), viewport}).promise;
      if (renderId !== thumbsRenderId) return;
      if (delta) canvas.style.transform = `rotate(${delta}deg)`;

      const card = document.createElement('div');
      card.className = 'thumb';
      card.setAttribute('role', 'button');
      card.tabIndex = 0;
      card.setAttribute('aria-label', `Page ${pos+1}`);
      card.draggable = (state.tool.id==='reorder');
      card.dataset.pos = pos;
      if (state.tool.id==='remove' && state.removedSet.has(origIdx)) card.classList.add('removed');
      card.appendChild(canvas);
      const idxLbl = document.createElement('div');
      idxLbl.className='idx'; idxLbl.textContent = delta ? `Page ${pos+1} (+${delta}°)` : `Page ${pos+1}`;
      card.appendChild(idxLbl);

      card.addEventListener('keydown', (e)=>{
        if (e.target !== card) return;
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          card.click();
        }
      });

      if (state.tool.id==='remove'){
        const mark = document.createElement('div'); mark.className='mark';
        const isRemoved = state.removedSet.has(origIdx);
        mark.textContent = isRemoved ? '✕' : '';
        card.setAttribute('aria-pressed', String(isRemoved));
        card.appendChild(mark);
        card.addEventListener('click', ()=>{
          if (state.removedSet.has(origIdx)) state.removedSet.delete(origIdx); else state.removedSet.add(origIdx);
          const nowRemoved = state.removedSet.has(origIdx);
          card.classList.toggle('removed', nowRemoved);
          mark.textContent = nowRemoved ? '✕' : '';
          card.setAttribute('aria-pressed', String(nowRemoved));
        });
      }
      if (state.tool.id==='extract' || state.tool.id==='export-png'){
        const mark = document.createElement('div'); mark.className='mark';
        const isKept = state.keepSet.has(origIdx);
        mark.textContent = isKept ? '✓' : '';
        card.setAttribute('aria-pressed', String(isKept));
        card.appendChild(mark);
        card.addEventListener('click', ()=>{
          if (state.keepSet.has(origIdx)) state.keepSet.delete(origIdx); else state.keepSet.add(origIdx);
          const nowKept = state.keepSet.has(origIdx);
          mark.textContent = nowKept ? '✓' : '';
          card.setAttribute('aria-pressed', String(nowKept));
        });
      }
      if (state.tool.id==='rotate'){
        const actions = document.createElement('div'); actions.className='mini-actions';
        const rb = document.createElement('button');
        rb.type = 'button';
        rb.className='btn small secondary';
        rb.textContent='⟳';
        rb.setAttribute('aria-label', `Rotate page ${pos+1} 90 degrees`);
        rb.onclick=(e)=>{
          e.stopPropagation();
          const nextDelta = ((state.rotationDelta[origIdx]||0)+90)%360;
          state.rotationDelta[origIdx] = nextDelta;
          canvas.style.transform = nextDelta ? `rotate(${nextDelta}deg)` : '';
          idxLbl.textContent = nextDelta ? `Page ${pos+1} (+${nextDelta}°)` : `Page ${pos+1}`;
        };
        actions.appendChild(rb); card.appendChild(actions);
      }
      if (state.tool.id==='text'){
        card.addEventListener('click', ()=> openTextEditor(pos));
      }
      if (state.tool.id==='edit'){
        card.addEventListener('click', ()=> openEditTextEditor(pos));
      }
      if (state.tool.id==='redact'){
        card.addEventListener('click', ()=> openRedactEditor(pos));
      }
      if (state.tool.id==='signature'){
        card.addEventListener('click', ()=> openSignatureEditor(pos));
      }
      if (state.tool.id==='reorder'){
        const actions = document.createElement('div'); actions.className='mini-actions';
        const movePage = (from, to) => {
          const moved = state.pageOrder.splice(from,1)[0];
          state.pageOrder.splice(to,0,moved);
          renderThumbs();
        };
        const upBtn = document.createElement('button');
        upBtn.type = 'button'; upBtn.className = 'btn small secondary'; upBtn.textContent = '←';
        upBtn.setAttribute('aria-label', `Move page ${pos+1} earlier`);
        upBtn.disabled = (pos === 0);
        upBtn.onclick = (e)=>{ e.stopPropagation(); movePage(pos, pos - 1); };
        const downBtn = document.createElement('button');
        downBtn.type = 'button'; downBtn.className = 'btn small secondary'; downBtn.textContent = '→';
        downBtn.setAttribute('aria-label', `Move page ${pos+1} later`);
        downBtn.disabled = (pos === state.pageOrder.length - 1);
        downBtn.onclick = (e)=>{ e.stopPropagation(); movePage(pos, pos + 1); };
        actions.append(upBtn, downBtn);
        card.appendChild(actions);

        card.addEventListener('dragstart', ()=> card.classList.add('dragging'));
        card.addEventListener('dragend', ()=> card.classList.remove('dragging'));
        card.addEventListener('dragover', e=> e.preventDefault());
        card.addEventListener('drop', e=>{
          e.preventDefault();
          const dragEl = wrap.querySelector('.dragging');
          if (!dragEl) return;
          const from = parseInt(dragEl.dataset.pos);
          const to = pos;
          if (from===to) return;
          movePage(from, to);
        });
      }
      slots[pos].replaceWith(card);
    } finally {
      if (typeof pjsPage.cleanup === 'function') pjsPage.cleanup();
    }
  };

  try {
    const CONCURRENCY = Math.min(4, state.pageOrder.length);
    let nextPos = 0;
    const workers = Array.from({ length: CONCURRENCY }, async () => {
      while (nextPos < state.pageOrder.length) {
        if (renderId !== thumbsRenderId) return;
        const pos = nextPos++;
        await buildThumbCard(pos);
      }
    });
    await Promise.all(workers);
  } finally {
    pjsDoc.destroy();
  }
}

// --- Shared helper to render a PDF page onto a canvas ---
async function renderPageToCanvas(pageIndex, canvas, scale = 1.6){
  const bytes = await getPdfBytesForRender();
  const pjsDoc = await openPdfJsDoc(bytes);
  try {
    const pjsPage = await pjsDoc.getPage(pageIndex + 1);
    const viewport = pjsPage.getViewport({scale});
    canvas.width = viewport.width; canvas.height = viewport.height;
    canvas.style.width = viewport.width + 'px';
    canvas.style.height = viewport.height + 'px';
    await pjsPage.render({canvasContext:canvas.getContext('2d'), viewport}).promise;
    return viewport;
  } finally {
    pjsDoc.destroy();
  }
}

// --- Edit Text tool: click existing text runs (from the backend) and change them in place ---
async function openEditTextEditor(pos){
  const reqId = ++editRequestId;
  const backendUrl = getBackendUrl();
  if (!backendUrl){
    $('workspaceStatus').textContent = 'Edit Text needs a backend URL configured (click "Set Backend URL").';
    return;
  }
  const origIdx = state.pageOrder[pos];

  // render the visual canvas locally (fast, no round trip)
  const canvas = $('editorCanvas');
  let viewport;
  try {
    viewport = await renderPageToCanvas(origIdx, canvas, 1.6);
  } catch (err) {
    if (reqId === editRequestId) $('workspaceStatus').textContent = 'Could not render page: ' + err.message;
    return;
  }
  if (reqId !== editRequestId) return;

  const layer = $('textLayer');
  layer.style.width = viewport.width+'px';
  layer.style.height = viewport.height+'px';
  layer.innerHTML = '';
  $('editorCanvasWrap').classList.remove('hidden');
  $('editorCanvasWrap').scrollIntoView({behavior:getScrollBehavior()});

  // fetch the real text spans (position/font/size/color) from the backend
  $('workspaceStatus').textContent = 'Reading page text...';
  const form = new FormData();
  form.append('file', state.files[0]);
  form.append('page', origIdx);
  let inspectResult;
  try{
    const res = await fetch(`${backendUrl}/api/inspect`, { method:'POST', body: form, headers: { 'X-Requested-With': 'devshed-pdf' } });
    if (reqId !== editRequestId) return;
    if (!res.ok){ const body = await res.json().catch(()=>({})); throw new Error(typeof body.detail === 'string' ? body.detail : `backend returned ${res.status}`); }
    inspectResult = await res.json();
  } catch(err){
    if (reqId !== editRequestId) return;
    $('workspaceStatus').textContent = 'Backend error: ' + err.message;
    return;
  }
  if (reqId !== editRequestId) return;
  $('workspaceStatus').textContent = '';

  const pxPerPt = viewport.width / inspectResult.width; // == pdf.js scale, unless the page is rotated
  if (!state.edits[origIdx]) state.edits[origIdx] = {};
  const existingEdits = state.edits[origIdx];

  inspectResult.spans.forEach(span=>{
    const [x0,y0,x1,y1] = span.bbox;
    const span_el = document.createElement('span');
    span_el.contentEditable = 'true';
    span_el.setAttribute('aria-label', `Edit text: ${span.text}`);
    const already = existingEdits[span.id];
    span_el.textContent = already ? already.newText : span.text;
    if (already) span_el.classList.add('edited');
    span_el.style.left = (x0*pxPerPt)+'px';
    span_el.style.top = (y0*pxPerPt)+'px';
    span_el.style.width = ((x1-x0)*pxPerPt)+'px';
    span_el.style.height = ((y1-y0)*pxPerPt)+'px';
    span_el.style.fontSize = (span.size*pxPerPt)+'px';
    span_el.style.lineHeight = ((y1-y0)*pxPerPt)+'px';

    span_el.addEventListener('blur', ()=>{
      const val = span_el.textContent;
      if (val === span.text){
        delete existingEdits[span.id];
        span_el.classList.remove('edited');
      } else {
        span_el.classList.add('edited');
        existingEdits[span.id] = {
          page: origIdx, bbox: span.bbox, newText: val,
          font: span.font, size: span.size, color: span.color, flags: span.flags
        };
      }
    });

    layer.appendChild(span_el);
  });
}


// --- Add Text tool: click-to-place on a single page ---
async function openTextEditor(pos){
  const reqId = ++editRequestId;
  const origIdx = state.pageOrder[pos];
  const scale = 1.4;
  const canvas = $('editorCanvas');
  $('textLayer').innerHTML = '';
  $('textLayer').style.width = $('textLayer').style.height = '';
  try {
    await renderPageToCanvas(origIdx, canvas, scale);
  } catch (err) {
    if (reqId === editRequestId) $('workspaceStatus').textContent = 'Could not render page: ' + err.message;
    return;
  }
  if (reqId !== editRequestId) return;
  $('editorCanvasWrap').classList.remove('hidden');
  $('editorCanvasWrap').scrollIntoView({behavior:getScrollBehavior()});

  if (!state.texts[origIdx]) state.texts[origIdx] = [];
  const baseImage = canvas.getContext('2d').getImageData(0,0,canvas.width,canvas.height);

  function redraw(){
    const ctx = canvas.getContext('2d');
    ctx.putImageData(baseImage,0,0);
    state.texts[origIdx].forEach(t=>{
      ctx.fillStyle = '#000000'; ctx.font = '20px sans-serif';
      ctx.fillText(t.text, t.x, t.y);
    });
  }
  redraw();

  canvas.onclick = async (e)=>{
    const rect = canvas.getBoundingClientRect();
    const x = (e.clientX-rect.left) * (canvas.width/rect.width);
    const y = (e.clientY-rect.top) * (canvas.height/rect.height);
    const text = await openTextInputDialog({
      title: 'Add Text Annotation',
      label: 'Text to add at selected position',
      placeholder: 'Type annotation text…',
      allowEmpty: false,
    });
    if (!text) return;
    state.texts[origIdx].push({x,y,text,scale});
    redraw();
  };
}

// --- Redact Box tool: drag-to-draw black rectangles on a single page ---
async function openRedactEditor(pos){
  const reqId = ++editRequestId;
  state.activeRedactPos = pos;
  const origIdx = state.pageOrder[pos];
  const scale = 1.4;
  const canvas = $('editorCanvas');
  $('textLayer').innerHTML = '';
  $('textLayer').style.width = $('textLayer').style.height = '';
  canvas.classList.add('redact-mode');
  try {
    await renderPageToCanvas(origIdx, canvas, scale);
  } catch (err) {
    if (reqId === editRequestId) $('workspaceStatus').textContent = 'Could not render page: ' + err.message;
    return;
  }
  if (reqId !== editRequestId) return;
  $('editorCanvasWrap').classList.remove('hidden');
  $('editorCanvasWrap').scrollIntoView({behavior:getScrollBehavior()});

  if (!state.redactions[origIdx]) state.redactions[origIdx] = [];
  const baseImage = canvas.getContext('2d').getImageData(0,0,canvas.width,canvas.height);
  let dragStart = null;
  let dragCurrent = null;

  function updateBoxStatus(){
    const count = state.redactions[origIdx].length;
    $('workspaceStatus').textContent = `Page ${pos + 1}: ${count} redaction box${count === 1 ? '' : 'es'}. Pages with boxes are flattened to images on Process, so their text is removed (not selectable or searchable). Other pages that share content with a redacted page are flattened too.`;
  }

  function redraw(){
    const ctx = canvas.getContext('2d');
    ctx.putImageData(baseImage,0,0);
    ctx.fillStyle = '#000000';
    state.redactions[origIdx].forEach(b=>{
      ctx.fillRect(b.x, b.y, b.width, b.height);
    });
    if (dragStart && dragCurrent){
      const rx = Math.min(dragStart.x, dragCurrent.x);
      const ry = Math.min(dragStart.y, dragCurrent.y);
      const rw = Math.abs(dragCurrent.x - dragStart.x);
      const rh = Math.abs(dragCurrent.y - dragStart.y);
      ctx.fillStyle = 'rgba(0, 0, 0, 0.75)';
      ctx.fillRect(rx, ry, rw, rh);
      ctx.strokeStyle = '#c8102e';
      ctx.lineWidth = 2;
      ctx.strokeRect(rx, ry, rw, rh);
    }
  }
  redraw();
  updateBoxStatus();

  const toCanvasCoords = (e) => {
    const rect = canvas.getBoundingClientRect();
    return {
      x: Math.max(0, Math.min(canvas.width, (e.clientX - rect.left) * (canvas.width / rect.width))),
      y: Math.max(0, Math.min(canvas.height, (e.clientY - rect.top) * (canvas.height / rect.height))),
    };
  };

  canvas.onpointerdown = (e) => {
    if (e.button !== undefined && e.button !== 0) return;
    try { canvas.setPointerCapture(e.pointerId); } catch (_) {}
    dragStart = toCanvasCoords(e);
    dragCurrent = dragStart;
    redraw();
  };
  canvas.onpointermove = (e) => {
    if (!dragStart) return;
    dragCurrent = toCanvasCoords(e);
    redraw();
  };
  const finishDrag = (e) => {
    if (!dragStart) return;
    try { if (canvas.hasPointerCapture?.(e.pointerId)) canvas.releasePointerCapture(e.pointerId); } catch (_) {}
    const end = toCanvasCoords(e);
    const rx = Math.min(dragStart.x, end.x);
    const ry = Math.min(dragStart.y, end.y);
    const rw = Math.abs(end.x - dragStart.x);
    const rh = Math.abs(end.y - dragStart.y);
    dragStart = null;
    dragCurrent = null;
    if (rw >= 4 && rh >= 4) {
      state.redactions[origIdx].push({ x: rx, y: ry, width: rw, height: rh, scale });
    }
    redraw();
    updateBoxStatus();
  };
  canvas.onpointerup = finishDrag;
  canvas.onpointercancel = () => {
    dragStart = null;
    dragCurrent = null;
    redraw();
  };
}

// --- Signature & Stamp tool ---
function initSignaturePad() {
  const sigCanvas = $('sigCanvas');
  if (!sigCanvas) return;
  const ctx = sigCanvas.getContext('2d');
  ctx.clearRect(0, 0, sigCanvas.width, sigCanvas.height);
  state.sigPadDirty = false;

  if (sigCanvas.dataset.bound === '1') return;
  sigCanvas.dataset.bound = '1';

  let drawing = false;
  let lastPt = null;

  const getPt = (e) => {
    const rect = sigCanvas.getBoundingClientRect();
    return {
      x: (e.clientX - rect.left) * (sigCanvas.width / rect.width),
      y: (e.clientY - rect.top) * (sigCanvas.height / rect.height),
    };
  };

  sigCanvas.addEventListener('pointerdown', (e) => {
    if (e.button !== undefined && e.button !== 0) return;
    sigCanvas.setPointerCapture(e.pointerId);
    drawing = true;
    lastPt = getPt(e);
    ctx.strokeStyle = ($('sigColor') && $('sigColor').value) || '#111827';
    ctx.lineWidth = 2.6;
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';
    ctx.beginPath();
    ctx.moveTo(lastPt.x, lastPt.y);
    ctx.lineTo(lastPt.x + 0.01, lastPt.y + 0.01);
    ctx.stroke();
    state.sigPadDirty = true;
  });

  sigCanvas.addEventListener('pointermove', (e) => {
    if (!drawing) return;
    const pt = getPt(e);
    ctx.beginPath();
    ctx.moveTo(lastPt.x, lastPt.y);
    ctx.lineTo(pt.x, pt.y);
    ctx.stroke();
    lastPt = pt;
  });

  const endDraw = () => {
    drawing = false;
    lastPt = null;
  };
  sigCanvas.addEventListener('pointerup', endDraw);
  sigCanvas.addEventListener('pointercancel', endDraw);

  $('sigClearBtn').addEventListener('click', () => {
    ctx.clearRect(0, 0, sigCanvas.width, sigCanvas.height);
    state.sigPadDirty = false;
    $('workspaceStatus').textContent = 'Signature pad cleared.';
  });

  $('sigTextRenderBtn').addEventListener('click', () => {
    const text = ($('sigTextInput').value || '').trim();
    if (!text) {
      $('workspaceStatus').textContent = 'Enter text for the stamp fallback first.';
      return;
    }
    renderTextStampToSigCanvas(text);
    $('workspaceStatus').textContent = 'Text stamp rendered on pad. Click a page to place it.';
  });

  $('sigPlaceCoordsBtn').addEventListener('click', async () => {
    if (state.activeSignaturePos === null) {
      $('workspaceStatus').textContent = 'Click a page thumbnail first to choose which page to stamp.';
      return;
    }
    const xPt = parseFloat($('sigX').value);
    const yPt = parseFloat($('sigY').value);
    if (!Number.isFinite(xPt) || !Number.isFinite(yPt) || xPt < 0 || yPt < 0) {
      $('workspaceStatus').textContent = 'Enter valid non-negative X and Y coordinates in points.';
      return;
    }
    const stampData = await exportSignaturePng();
    if (!stampData) {
      $('workspaceStatus').textContent = 'Draw a signature or enter a text stamp first.';
      return;
    }
    const origIdx = state.pageOrder[state.activeSignaturePos];
    if (!state.signatures[origIdx]) state.signatures[origIdx] = [];
    const scale = 1.4;
    state.signatures[origIdx].push({
      ...stampData,
      x: xPt * scale,
      y: yPt * scale,
      scale,
    });
    openSignatureEditor(state.activeSignaturePos);
  });
}

function renderTextStampToSigCanvas(text) {
  const sigCanvas = $('sigCanvas');
  if (!sigCanvas) return;
  const ctx = sigCanvas.getContext('2d');
  ctx.clearRect(0, 0, sigCanvas.width, sigCanvas.height);
  const ink = ($('sigColor') && $('sigColor').value) || '#111827';
  ctx.fillStyle = ink;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  let fontSize = 42;
  ctx.font = `italic 600 ${fontSize}px Georgia, "Times New Roman", serif`;
  while (fontSize > 16 && ctx.measureText(text).width > sigCanvas.width - 28) {
    fontSize -= 2;
    ctx.font = `italic 600 ${fontSize}px Georgia, "Times New Roman", serif`;
  }
  ctx.fillText(text, sigCanvas.width / 2, sigCanvas.height / 2);
  state.sigPadDirty = true;
}

async function exportSignaturePng() {
  const sigCanvas = $('sigCanvas');
  if (!sigCanvas) return null;
  if (!state.sigPadDirty) {
    const fallbackText = ($('sigTextInput') && $('sigTextInput').value || '').trim();
    if (fallbackText) {
      renderTextStampToSigCanvas(fallbackText);
    } else {
      return null;
    }
  }
  const dataUrl = sigCanvas.toDataURL('image/png');
  const base64 = dataUrl.split(',')[1] || '';
  const binary = atob(base64);
  const pngBytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) pngBytes[i] = binary.charCodeAt(i);
  const widthPt = Math.max(24, Math.min(500, parseFloat($('sigWidthPt')?.value) || 140));
  const aspect = sigCanvas.height / sigCanvas.width;
  const heightPt = widthPt * aspect;
  const img = new Image();
  await new Promise((resolve, reject) => {
    img.onload = resolve;
    img.onerror = reject;
    img.src = dataUrl;
  });
  return { pngBytes, dataUrl, img, widthPt, heightPt };
}

async function openSignatureEditor(pos) {
  const reqId = ++editRequestId;
  state.activeSignaturePos = pos;
  const origIdx = state.pageOrder[pos];
  const scale = 1.4;
  const canvas = $('editorCanvas');
  $('textLayer').innerHTML = '';
  $('textLayer').style.width = $('textLayer').style.height = '';
  try {
    await renderPageToCanvas(origIdx, canvas, scale);
  } catch (err) {
    if (reqId === editRequestId) $('workspaceStatus').textContent = 'Could not render page: ' + err.message;
    return;
  }
  if (reqId !== editRequestId) return;
  $('editorCanvasWrap').classList.remove('hidden');
  $('editorCanvasWrap').scrollIntoView({ behavior: getScrollBehavior() });

  if (!state.signatures[origIdx]) state.signatures[origIdx] = [];
  const baseImage = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height);

  function updateStatus() {
    const count = state.signatures[origIdx].length;
    $('workspaceStatus').textContent = `Page ${pos + 1}: ${count} signature stamp${count === 1 ? '' : 's'}. Click on the page to place.`;
  }

  function redraw() {
    const ctx = canvas.getContext('2d');
    ctx.putImageData(baseImage, 0, 0);
    state.signatures[origIdx].forEach((s) => {
      const w = s.widthPt * s.scale;
      const h = s.heightPt * s.scale;
      ctx.drawImage(s.img, s.x, s.y, w, h);
    });
  }
  redraw();
  updateStatus();

  canvas.onclick = async (e) => {
    const stampData = await exportSignaturePng();
    if (!stampData) {
      $('workspaceStatus').textContent = 'Draw a signature or enter a text stamp first.';
      return;
    }
    const rect = canvas.getBoundingClientRect();
    const cx = (e.clientX - rect.left) * (canvas.width / rect.width);
    const cy = (e.clientY - rect.top) * (canvas.height / rect.height);
    const w = stampData.widthPt * scale;
    const h = stampData.heightPt * scale;
    state.signatures[origIdx].push({
      ...stampData,
      x: Math.max(0, cx - w / 2),
      y: Math.max(0, cy - h / 2),
      scale,
    });
    redraw();
    updateStatus();
  };
}

// --- Metadata Inspector & Privacy Scrubber ---
function renderMetadataPanel() {
  const panel = $('metadataPanel');
  if (!panel || !state.pdfDoc) return;
  panel.classList.remove('hidden');

  if (!state.metadata) {
    state.metadata = {
      title: state.pdfDoc.getTitle() || '',
      author: state.pdfDoc.getAuthor() || '',
      subject: state.pdfDoc.getSubject() || '',
      creator: state.pdfDoc.getCreator() || '',
      producer: state.pdfDoc.getProducer() || '',
    };
  }

  const pageCount = state.pdfDoc.getPageCount();
  panel.innerHTML = '';

  const header = document.createElement('div');
  header.className = 'meta-header';

  const countBadge = document.createElement('span');
  countBadge.className = 'meta-badge';
  countBadge.id = 'metaPageCount';
  countBadge.textContent = `Page Count: ${pageCount}`;

  const scrubBtn = document.createElement('button');
  scrubBtn.type = 'button';
  scrubBtn.id = 'scrubMetadataBtn';
  scrubBtn.className = 'btn secondary small';
  scrubBtn.textContent = 'Scrub All Metadata';
  scrubBtn.setAttribute('aria-label', 'Scrub all PDF metadata fields to empty strings');

  header.append(countBadge, scrubBtn);
  panel.appendChild(header);

  const grid = document.createElement('div');
  grid.className = 'meta-grid';

  const fields = [
    { key: 'title', label: 'Title' },
    { key: 'author', label: 'Author' },
    { key: 'subject', label: 'Subject' },
    { key: 'creator', label: 'Creator' },
    { key: 'producer', label: 'Producer' },
  ];

  const inputs = {};
  fields.forEach(({ key, label }) => {
    const wrap = document.createElement('label');
    wrap.className = 'meta-field';
    wrap.setAttribute('for', `meta-${key}`);
    wrap.textContent = label;

    const inp = document.createElement('input');
    inp.type = 'text';
    inp.id = `meta-${key}`;
    inp.value = state.metadata[key];
    inp.placeholder = '(empty)';
    inp.setAttribute('aria-label', `PDF ${label} metadata`);
    inp.addEventListener('input', () => {
      state.metadata[key] = inp.value;
      state.metadataScrubbed = false;
    });
    inputs[key] = inp;
    wrap.appendChild(inp);
    grid.appendChild(wrap);
  });

  panel.appendChild(grid);

  scrubBtn.addEventListener('click', () => {
    fields.forEach(({ key }) => {
      state.metadata[key] = '';
      inputs[key].value = '';
    });
    state.metadataScrubbed = true;
    $('workspaceStatus').textContent = 'All metadata fields scrubbed to empty. Click Process to download.';
  });
}

// --- Zero-Upload Cryptographic PDF Tamper Seal & Verifier ---
const SEAL_PREFIX = 'DevShed-Seal:';
const SEAL_REGEX = /DevShed-Seal:\s*sha256:([0-9a-f]{64})/i;

function extractEmbeddedSeal(pdfDoc) {
  if (!pdfDoc) return null;
  const subject = pdfDoc.getSubject() || '';
  const kw = pdfDoc.getKeywords() || '';
  const match = subject.match(SEAL_REGEX) || kw.match(SEAL_REGEX);
  return match ? match[1].toLowerCase() : null;
}

async function computePdfCanonicalFingerprint(bytes) {
  if (!crypto || !crypto.subtle) {
    throw new Error('Web Crypto API (crypto.subtle) is unavailable in this browser context.');
  }
  const pjsDoc = await openPdfJsDoc(bytes);
  try {
    const pageCount = pjsDoc.numPages;
    const dims = [];
    const textPages = [];
    for (let i = 1; i <= pageCount; i++) {
      const page = await pjsDoc.getPage(i);
      const vp = page.getViewport({ scale: 1, rotation: page.rotate });
      dims.push(`${Math.round(vp.width * 100) / 100}x${Math.round(vp.height * 100) / 100}`);
      const tc = await page.getTextContent();
      const pageText = (tc.items || []).map(it => it.str || '').join(' ').replace(/\s+/g, ' ').trim();
      textPages.push(pageText);
    }
    const canonical = JSON.stringify({
      v: 1,
      pages: pageCount,
      dims,
      text: textPages,
    });
    const encoded = new TextEncoder().encode(canonical);
    const digestBuf = await crypto.subtle.digest('SHA-256', encoded);
    const hashHex = Array.from(new Uint8Array(digestBuf))
      .map(b => b.toString(16).padStart(2, '0'))
      .join('');
    return { hashHex, pageCount, dims };
  } finally {
    await pjsDoc.destroy();
  }
}

function renderSealPanel() {
  const panel = $('sealPanel');
  if (!panel || !state.pdfDoc) return;
  panel.classList.remove('hidden');
  panel.innerHTML = '';

  const pageCount = state.pdfDoc.getPageCount();
  const embeddedHash = extractEmbeddedSeal(state.pdfDoc);

  const header = document.createElement('div');
  header.className = 'meta-header';

  const infoBadge = document.createElement('span');
  infoBadge.className = 'meta-badge';
  infoBadge.id = 'sealStatusBadge';
  infoBadge.textContent = embeddedHash
    ? `Pages: ${pageCount} | Embedded Seal: sha256:${embeddedHash.slice(0, 16)}…`
    : `Pages: ${pageCount} | Embedded Seal: None`;

  const verifyBtn = document.createElement('button');
  verifyBtn.type = 'button';
  verifyBtn.id = 'verifySealBtn';
  verifyBtn.className = 'btn secondary small';
  verifyBtn.textContent = 'Verify Seal';
  verifyBtn.setAttribute('aria-label', 'Verify cryptographic DevShed-Seal against PDF content');

  header.append(infoBadge, verifyBtn);
  panel.appendChild(header);

  const desc = document.createElement('p');
  desc.className = 'status';
  desc.style.marginTop = '0';
  desc.textContent = 'Computes a local SHA-256 canonical fingerprint (page count + page dimensions + text digest) and embeds DevShed-Seal into PDF Subject & Keywords metadata.';
  panel.appendChild(desc);

  const resultBox = document.createElement('div');
  resultBox.id = 'sealVerifyResult';
  resultBox.className = 'seal-result hidden';
  resultBox.setAttribute('role', 'status');
  resultBox.setAttribute('aria-live', 'polite');
  panel.appendChild(resultBox);

  verifyBtn.addEventListener('click', async () => {
    verifyBtn.disabled = true;
    resultBox.className = 'seal-result';
    resultBox.textContent = 'Computing SHA-256 canonical fingerprint…';
    try {
      const bytes = await getPdfBytesForRender();
      const { hashHex } = await computePdfCanonicalFingerprint(bytes);
      const currentEmbedded = extractEmbeddedSeal(state.pdfDoc);
      if (!currentEmbedded) {
        resultBox.className = 'seal-result seal-none';
        resultBox.textContent = `UNSEALED — No DevShed-Seal found in metadata. Current fingerprint: sha256:${hashHex}`;
      } else if (currentEmbedded === hashHex) {
        resultBox.className = 'seal-result seal-valid';
        resultBox.textContent = `VALID SEAL — Document integrity verified. sha256:${hashHex}`;
      } else {
        resultBox.className = 'seal-result seal-invalid';
        resultBox.textContent = `TAMPERED / MISMATCH — Embedded sha256:${currentEmbedded} does NOT match computed sha256:${hashHex}`;
      }
    } catch (err) {
      resultBox.className = 'seal-result seal-invalid';
      resultBox.textContent = 'Verification error: ' + err.message;
    } finally {
      verifyBtn.disabled = false;
    }
  });
}

async function doSeal() {
  const bytes = await getPdfBytesForRender();
  const { hashHex } = await computePdfCanonicalFingerprint(bytes);
  const sealTag = `${SEAL_PREFIX} sha256:${hashHex}`;

  const out = await cloneDocForOrder(state.pageOrder);
  const existingSubject = (out.getSubject() || '').replace(new RegExp(SEAL_REGEX.source, 'gi'), '').replace(/\s*\|\s*$/, '').trim();
  out.setSubject(existingSubject ? `${existingSubject} | ${sealTag}` : sealTag);

  const rawKw = out.getKeywords() || '';
  const kwList = rawKw
    .split(/[,\s]+/)
    .map(k => k.trim())
    .filter(k => k && !/^DevShed-Seal:/i.test(k) && !/^sha256:[0-9a-f]{64}$/i.test(k));
  kwList.push(sealTag);
  out.setKeywords(kwList);

  return out.save();
}

// ---------- Process ----------
$('processBtn').addEventListener('click', async ()=>{
  if (!state.tool) return;
  if (state.tool.id === 'merge' && state.files.length < 2){
    $('workspaceStatus').textContent = 'Add at least 2 files to merge.';
    return;
  }
  if (state.tool.id === 'img-to-pdf' && state.files.length < 1){
    $('workspaceStatus').textContent = 'Add at least 1 image to convert.';
    return;
  }
  const processBtn = $('processBtn');
  processBtn.disabled = true;
  $('workspaceStatus').textContent = 'Processing...';
  try{
    let outBytes, filename, mime='application/pdf';
    switch(state.tool.id){
      case 'merge': { outBytes = await doMerge(); filename='merged.pdf'; break; }
      case 'split': { outBytes = await doSplit(); filename='split-pages.zip'; mime='application/zip'; break; }
      case 'remove': { outBytes = await doKeepExcluding(state.removedSet); filename='removed-pages.pdf'; break; }
      case 'extract': { outBytes = await doKeepOnly(state.keepSet); filename='extracted-pages.pdf'; break; }
      case 'reorder': { outBytes = await doReorder(); filename='reordered.pdf'; break; }
      case 'rotate': { outBytes = await doRotate(); filename='rotated.pdf'; break; }
      case 'numbers': { outBytes = await doPageNumbers(); filename='numbered.pdf'; break; }
      case 'text': { outBytes = await doAddText(); filename='edited.pdf'; break; }
      case 'watermark': { outBytes = await doWatermark(); filename='watermarked.pdf'; break; }
      case 'redact': { outBytes = await doRedact(); filename='redacted.pdf'; break; }
      case 'export-png': { outBytes = await doExportPng(); filename='pages-png.zip'; mime='application/zip'; break; }
      case 'img-to-pdf': { outBytes = await doImagesToPdf(); filename='images.pdf'; break; }
      case 'signature': { outBytes = await doSignature(); filename='signed.pdf'; break; }
      case 'metadata': { outBytes = await doMetadata(); filename='scrubbed.pdf'; break; }
      case 'seal': { outBytes = await doSeal(); filename='sealed.pdf'; break; }
      case 'edit': {
        if (!getBackendUrl()) {
          $('workspaceStatus').textContent = 'Edit Text needs a backend URL configured (click "Set Backend URL").';
          return;
        }
        outBytes = await doEditText();
        filename='edited.pdf';
        break;
      }
      default:
        throw new Error(`Unsupported tool: ${state.tool.id}`);
    }
    showResult(outBytes, filename, mime);
    if (state.tool.id === 'redact') {
      $('resultText').textContent += ' Redacted pages, and any page sharing content with one, were flattened to images; their original text is gone.';
    }
  } catch(err){
    $('workspaceStatus').textContent = 'Error: ' + err.message;
  } finally {
    processBtn.disabled = false;
  }
});

async function doMerge(){
  if (typeof PDFLib === 'undefined' || !PDFDocument) {
    throw new Error('PDF library failed to load. Please reload the page.');
  }
  const out = await PDFDocument.create();
  for (const bytes of state.fileBytes){
    const src = await PDFDocument.load(bytes);
    const pages = await out.copyPages(src, src.getPages().map((_,i)=>i));
    pages.forEach(p=> out.addPage(p));
  }
  return out.save();
}

async function doSplit(){
  if (typeof PDFLib === 'undefined' || !PDFDocument) {
    throw new Error('PDF library failed to load. Please reload the page.');
  }
  if (typeof JSZip === 'undefined') {
    throw new Error('JSZip library failed to load. Please reload the page.');
  }
  const zip = new JSZip();
  const total = state.pdfDoc.getPageCount();
  for (let i=0;i<total;i++){
    const single = await PDFDocument.create();
    const [p] = await single.copyPages(state.pdfDoc, [i]);
    single.addPage(p);
    const bytes = await single.save();
    zip.file(`page-${i+1}.pdf`, bytes);
  }
  return zip.generateAsync({type:'uint8array'});
}

async function cloneDocForOrder(order){
  if (typeof PDFLib === 'undefined' || !PDFDocument) {
    throw new Error('PDF library failed to load. Please reload the page.');
  }
  if (!order.length) throw new Error('Select at least one page to keep.');
  const out = await PDFDocument.create();
  const pages = await out.copyPages(state.pdfDoc, order);
  pages.forEach(p=> out.addPage(p));
  return out;
}

async function copyOrderTo(order){
  const out = await cloneDocForOrder(order);
  return out.save();
}

async function doKeepExcluding(excludeSet){
  return copyOrderTo(state.pageOrder.filter(i=> !excludeSet.has(i)));
}
async function doKeepOnly(keepSet){
  return copyOrderTo(state.pageOrder.filter(i=> keepSet.has(i)));
}
async function doReorder(){
  return copyOrderTo(state.pageOrder);
}

async function doRotate(){
  const out = await cloneDocForOrder(state.pageOrder);
  state.pageOrder.forEach((origIdx, outIdx)=>{
    const delta = state.rotationDelta[origIdx]||0;
    if (!delta) return;
    const page = out.getPage(outIdx);
    page.setRotation(degrees((page.getRotation().angle + delta) % 360));
  });
  return out.save();
}

function visualToPdfCoords(page, vx, vy) {
  const { x: cropX, y: cropY, width: cropW, height: cropH } = page.getCropBox();
  const angle = ((page.getRotation().angle % 360) + 360) % 360;
  switch (angle) {
    case 90:
      return { x: cropX + vy, y: cropY + vx, rotate: degrees(90) };
    case 180:
      return { x: cropX + cropW - vx, y: cropY + vy, rotate: degrees(180) };
    case 270:
      return { x: cropX + cropW - vy, y: cropY + cropH - vx, rotate: degrees(270) };
    default:
      return { x: cropX + vx, y: cropY + cropH - vy, rotate: degrees(0) };
  }
}

function drawTextSafe(page, text, options) {
  try {
    page.drawText(text, options);
  } catch (err) {
    if (err && /WinAnsi|encode/i.test(err.message)) {
      throw new Error(`Cannot encode "${text}" with the built-in PDF font (only standard Latin/WinAnsi characters are supported).`);
    }
    throw err;
  }
}

async function doPageNumbers(){
  const out = await cloneDocForOrder(state.pageOrder);
  state.pageOrder.forEach((_, outIdx)=>{
    const page = out.getPage(outIdx);
    const { width: cropW, height: cropH } = page.getCropBox();
    const angle = ((page.getRotation().angle % 360) + 360) % 360;
    const vw = (angle === 90 || angle === 270) ? cropH : cropW;
    const vh = (angle === 90 || angle === 270) ? cropW : cropH;
    const pos = visualToPdfCoords(page, vw / 2 - 4, vh - 20);
    drawTextSafe(page, String(outIdx + 1), { x: pos.x, y: pos.y, size: 12, color: rgb(0, 0, 0), rotate: pos.rotate });
  });
  return out.save();
}

async function doAddText(){
  const out = await cloneDocForOrder(state.pageOrder);
  state.pageOrder.forEach((origIdx, outIdx)=>{
    const items = state.texts[origIdx];
    if (!items || !items.length) return;
    const page = out.getPage(outIdx);
    items.forEach(t=>{
      const pos = visualToPdfCoords(page, t.x / t.scale, t.y / t.scale);
      drawTextSafe(page, t.text, { x: pos.x, y: pos.y, size: 14, color: rgb(0, 0, 0), rotate: pos.rotate });
    });
  });
  return out.save();
}

async function doSignature(){
  const hasAny = state.pageOrder.some((origIdx) => state.signatures[origIdx] && state.signatures[origIdx].length > 0);
  if (!hasAny) {
    throw new Error('Click a page thumbnail and place at least one signature stamp first.');
  }
  const out = await cloneDocForOrder(state.pageOrder);
  const embeddedCache = new Map();
  for (let outIdx = 0; outIdx < state.pageOrder.length; outIdx++) {
    const origIdx = state.pageOrder[outIdx];
    const stamps = state.signatures[origIdx];
    if (!stamps || !stamps.length) continue;
    const page = out.getPage(outIdx);
    for (const stamp of stamps) {
      let embedded = embeddedCache.get(stamp.dataUrl);
      if (!embedded) {
        embedded = await out.embedPng(stamp.pngBytes);
        embeddedCache.set(stamp.dataUrl, embedded);
      }
      const vx = stamp.x / stamp.scale;
      const vy = stamp.y / stamp.scale;
      const pos = visualToPdfCoords(page, vx, vy + stamp.heightPt);
      page.drawImage(embedded, {
        x: pos.x,
        y: pos.y,
        width: stamp.widthPt,
        height: stamp.heightPt,
        rotate: pos.rotate,
      });
    }
  }
  return out.save();
}

async function doMetadata(){
  const out = await cloneDocForOrder(state.pageOrder);
  const meta = state.metadata || {};
  out.setTitle(meta.title ?? '');
  out.setAuthor(meta.author ?? '');
  out.setSubject(meta.subject ?? '');
  out.setCreator(meta.creator ?? '');
  out.setProducer(meta.producer ?? '');
  const allEmpty = [meta.title, meta.author, meta.subject, meta.creator, meta.producer].every(v => !v);
  if (state.metadataScrubbed || allEmpty) {
    out.setKeywords([]);
  }
  return out.save();
}

async function doWatermark(){
  const text = (state.watermarkText || '').trim();
  if (!text) throw new Error('Enter watermark text first.');
  const opacity = Math.max(0.05, Math.min(1, Number(state.watermarkOpacity) || 0.25));
  const out = await cloneDocForOrder(state.pageOrder);
  const font = await out.embedFont(StandardFonts.HelveticaBold);

  state.pageOrder.forEach((_, outIdx)=>{
    const page = out.getPage(outIdx);
    const { width: cropW, height: cropH } = page.getCropBox();
    const angle = ((page.getRotation().angle % 360) + 360) % 360;
    const vw = (angle === 90 || angle === 270) ? cropH : cropW;
    const vh = (angle === 90 || angle === 270) ? cropW : cropH;

    let size = Math.max(24, Math.min(72, Math.min(vw, vh) * 0.12));
    const maxDiagSpan = Math.hypot(vw, vh) * 0.7;
    const baseWidth = font.widthOfTextAtSize(text, size);
    if (baseWidth > maxDiagSpan && baseWidth > 0) {
      size = Math.max(12, size * (maxDiagSpan / baseWidth));
    }
    const tw = font.widthOfTextAtSize(text, size);
    const th = size * 0.7;
    const vx = vw / 2 - (tw / 2 - th / 2) * Math.SQRT1_2;
    const vy = vh / 2 + (tw / 2 + th / 2) * Math.SQRT1_2;
    const pos = visualToPdfCoords(page, vx, vy);

    drawTextSafe(page, text, {
      x: pos.x,
      y: pos.y,
      size,
      font,
      color: rgb(0.45, 0.45, 0.45),
      opacity,
      rotate: degrees((angle + 45) % 360),
    });
  });
  return out.save();
}

// --- Smart PII & Secret Auto-Redactor ---
const PII_PATTERNS = [
  { label: 'Email',       regex: /[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}/g },
  { label: 'Phone',       regex: /(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}\b/g },
  { label: 'SSN',         regex: /\b\d{3}-\d{2}-\d{4}\b/g },
  { label: 'Credit Card', regex: /\b(?:\d{4}[-\s]?){3}\d{4}\b/g },
  { label: 'AWS Key',     regex: /\bAKIA[0-9A-Z]{16}\b/g },
  { label: 'JWT',         regex: /\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b/g },
];

async function scanPageForPiiAndSecrets() {
  if (typeof pdfjsLib === 'undefined') {
    $('workspaceStatus').textContent = 'PDF.js library failed to load.';
    return;
  }
  if (!state.pageOrder.length) return;
  if (state.activeRedactPos === null) {
    await openRedactEditor(0);
  }
  const pos = state.activeRedactPos;
  if (pos === null) return;
  const origIdx = state.pageOrder[pos];
  const scale = 1.4;
  $('workspaceStatus').textContent = `Scanning page ${pos + 1} for PII & secrets…`;

  try {
    const bytes = await getPdfBytesForRender();
    const pjsDoc = await openPdfJsDoc(bytes);
    try {
      const pjsPage = await pjsDoc.getPage(origIdx + 1);
      const viewport = pjsPage.getViewport({ scale, rotation: pjsPage.rotate });
      const textContent = await pjsPage.getTextContent();

      if (!state.redactions[origIdx]) state.redactions[origIdx] = [];
      const existing = state.redactions[origIdx];
      const counts = {};
      let added = 0;

      for (const item of (textContent.items || [])) {
        const str = item.str;
        if (!str || !item.transform) continue;

        const tx = pdfjsLib.Util.transform(viewport.transform, item.transform);
        const fontHeight = Math.hypot(tx[2], tx[3]) || Math.hypot(tx[0], tx[1]) || ((item.height || 12) * scale);
        const itemWidth = (item.width || 0) * scale;
        // pdf.js gives no per-glyph positions and fonts are proportional, so a character-count
        // guess can leave part of a match visible. Box the whole text run instead, mapped through
        // its real transform so rotated pages are covered too.
        const along = Math.hypot(tx[0], tx[1]) || 1, upLen = Math.hypot(tx[2], tx[3]) || 1;
        const u = [tx[0] / along, tx[1] / along], up = [tx[2] / upLen, tx[3] / upLen];
        const xs = [], ys = [];
        for (const a of [0, Math.max(itemWidth, 12)]) for (const b of [-0.3 * fontHeight, 1.0 * fontHeight]) {
          xs.push(tx[4] + u[0] * a + up[0] * b);
          ys.push(tx[5] + u[1] * a + up[1] * b);
        }
        const rx = Math.max(0, Math.min(...xs) - 2), ry = Math.max(0, Math.min(...ys) - 2);
        const rw = Math.max(...xs) + 2 - rx, rh = Math.max(...ys) + 2 - ry;

        for (const { label, regex } of PII_PATTERNS) {
          regex.lastIndex = 0;
          let match;
          while ((match = regex.exec(str)) !== null) {
            const isDup = existing.some(b =>
              Math.abs(b.x - rx) < 4 && Math.abs(b.y - ry) < 4 &&
              Math.abs(b.width - rw) < 6 && Math.abs(b.height - rh) < 6
            );
            if (!isDup) {
              existing.push({ x: rx, y: ry, width: rw, height: rh, scale });
              added++;
            }
            counts[label] = (counts[label] || 0) + 1;
          }
        }
      }

      await openRedactEditor(pos);
      const summary = Object.entries(counts).map(([k, v]) => `${k}: ${v}`).join(', ');
      if (added > 0) {
        $('workspaceStatus').textContent = `Page ${pos + 1}: auto-added ${added} redaction box${added === 1 ? '' : 'es'} (${summary}). Click Process to apply.`;
      } else if (summary) {
        $('workspaceStatus').textContent = `Page ${pos + 1}: detected (${summary}) already boxed.`;
      } else {
        $('workspaceStatus').textContent = `Page ${pos + 1}: no PII or secrets detected.`;
      }
    } finally {
      await pjsDoc.destroy();
    }
  } catch (err) {
    $('workspaceStatus').textContent = 'PII scan error: ' + err.message;
  }
}

async function doRedact(){
  const totalBoxes = state.pageOrder.reduce((sum, origIdx)=>{
    const list = state.redactions[origIdx];
    return sum + (list ? list.length : 0);
  }, 0);
  if (!totalBoxes) throw new Error('Draw or add at least one redaction box first.');

  if (typeof PDFLib === 'undefined' || !PDFDocument) {
    throw new Error('PDF library failed to load. Please reload the page.');
  }
  // A drawn rectangle leaves the text underneath extractable, so every page with a box is
  // flattened: rendered to pixels, boxes painted in, and only that image goes into the output.
  const RENDER_SCALE = 2; // same 2x as PDF to PNG export
  const isRedacted = origIdx => (state.redactions[origIdx] || []).length > 0;
  const srcBytes = await getPdfBytesForRender();
  const src = await PDFDocument.load(srcBytes);
  const { PDFName, PDFNumber, PDFRef, PDFDict, PDFArray, PDFStream, PDFPageLeaf } = PDFLib;
  // copyPages follows a kept page's whole object graph, so a Resources dict, form XObject,
  // image or AcroForm field shared with a redacted page would carry its original content
  // into the output. A kept page is flattened too when anything it reaches is also reached by a
  // redacted page through a content path. On the redacted side, fonts (not Type3) and
  // [/ICCBased] colour spaces end the content path: they hold glyph shapes and colour maths,
  // not what the page says, and nearly every page shares them. Nor do inert objects count:
  // numbers/names/booleans only, no strings, streams or refs (a Chrome opacity graphics state),
  // which can carry no text. The kept side counts everything it reaches, so an object dressed
  // up as a font or profile there still matches the redacted page's content.
  const nm = k => PDFName.of(k);
  const { PDFBool, PDFInvalidObject } = PDFLib;
  // Whitelist: anything else (strings, streams, unparsed objects) may carry content. A dict with
  // a /Subtype (an annotation's strokes, say) is drawn, so it is never inert either. A ref is
  // allowed: the walk judges its target on its own, and the kept side walks it too, so a bare
  // container (a Resources dict shared by every MuPDF page) adds nothing its children don't.
  const isInert = obj => {
    if (obj instanceof PDFArray) return obj.asArray().every(isInert);
    if (obj instanceof PDFDict) return !obj.has(nm('Subtype')) && obj.values().every(isInert);
    return obj instanceof PDFNumber || obj instanceof PDFName || obj instanceof PDFBool || obj === PDFLib.PDFNull
      || obj instanceof PDFRef;
  };
  // Safety comes from where an object is used, as in pdf.js, never from its own /Type: a stream
  // labelled /Type /Font is still drawn if a page lists it as /Contents or an XObject.
  const isIcc = obj => obj instanceof PDFArray && obj.size() === 2 && obj.get(0) === nm('ICCBased');
  const isFontDict = obj => {
    const d = obj instanceof PDFStream ? obj.dict : obj;
    // pdf.js draws a Type0 with a Type3 descendant from the top dict's CharProcs/Resources.
    if (!(d instanceof PDFDict) || d.has(nm('CharProcs')) || d.has(nm('Resources'))) return false;
    const sub = d.get(nm('Subtype'));
    // Direct names only: an indirect /Subtype could resolve to Type3.
    return d.get(nm('Type')) === nm('Font') && sub instanceof PDFName && sub !== nm('Type3');
  };
  // ctx: how the object is used. 'res' a Resources dict; 'fontmap'/'csmap' its /Font and
  // /ColorSpace maps; 'font' a font-map entry; 'cs' a colour space.
  const childCtx = (ctx, key) =>
    ctx === 'res' ? (key === nm('Font') ? 'fontmap' : key === nm('ColorSpace') ? 'csmap' : null)
      : ctx === 'fontmap' ? 'font'
        : ctx === 'csmap' ? 'cs'
          : key === nm('Resources') ? 'res' : key === nm('ColorSpace') ? 'cs' : null;
  const safeAs = (ctx, obj) => (ctx === 'font' && isFontDict(obj)) || (ctx === 'cs' && isIcc(obj));
  // copyPages copies inherited Resources/MediaBox/CropBox/Rotate from the page tree onto each
  // page, so move them onto the leaves now and strip the tree: the walk then sees exactly what
  // gets copied. pdf-lib also parses any dict typed /Page or /Pages as a page object; only the
  // document's real pages and tree nodes are treated as such, any other one is walked as a dict.
  const realLeaves = new Set(), realPageTags = new Set(), treeTags = new Set(), treeNodes = new Set();
  src.getPages().forEach(({ node, ref }) => {
    realLeaves.add(node); realPageTags.add(ref.tag);
    PDFPageLeaf.InheritableEntries.forEach(key => {
      if (!node.get(nm(key))) { const v = node.getInheritableAttribute(nm(key)); if (v) node.set(nm(key), v); }
    });
    for (let r = node.get(nm('Parent')); r instanceof PDFRef && !treeTags.has(r.tag); ) {
      const t = src.context.lookup(r);
      if (!(t instanceof PDFDict)) break;
      treeTags.add(r.tag); treeNodes.add(t);
      r = t.get(nm('Parent'));
    }
  });
  treeNodes.forEach(t => PDFPageLeaf.InheritableEntries.forEach(key => t.delete(nm(key))));
  // Not /Parent: a widget inherits its drawn field value (/V, /DA, /DR...) through it.
  const NAV_KEYS = new Set(['Dest', 'D', 'P', 'Pg'].map(k => nm(k)));
  const reach = (node, kept) => {
    const refs = new Set(), pages = new Set(), seenContent = new Set(), seenSafe = new Set();
    let unreadable = false;
    // safe: below a font or ICC profile used as such (redacted side only).
    // nav: reached under a navigation key, where a page ref is a destination, not drawn.
    const walk = (obj, safe, ctx, nav) => {
      // pdf-lib can't see inside an object it failed to parse, but pdf.js may still draw it.
      if (obj instanceof PDFInvalidObject) { unreadable = true; return; }
      if (obj instanceof PDFRef) {
        const target = src.context.lookup(obj);
        if (target === undefined || target instanceof PDFInvalidObject) { unreadable = true; return; }
        // Page objects used as destinations (link /Dest, annot /P) are noted, never followed. On
        // the redacted side a page or tree node used any other way (listed as a font or an
        // annotation, which pdf.js will draw) is walked like any other object.
        if (realPageTags.has(obj.tag) && (kept || nav)) { pages.add(obj.tag); return; }
        // copyPages copies a page-tree node whole, Kids included, so only the redacted side stops.
        if (!kept && nav && treeTags.has(obj.tag)) return;
        const nowSafe = !kept && (safe || safeAs(ctx, target));
        if (kept || !(nowSafe || isInert(target))) refs.add(obj.tag);
        // A content visit is keyed by usage too: the same dict can be a /Font map on one path and a
        // drawn XObject on another, and its children must be judged under each. Safe visits stop
        // once any content visit of that object happened.
        const key = obj.tag + ' ' + ctx;
        if (nowSafe ? seenSafe.has(obj.tag) || seenContent.has(obj.tag) : seenContent.has(key)) return;
        if (nowSafe) seenSafe.add(obj.tag); else seenContent.add(key).add(obj.tag);
        walk(target, nowSafe, ctx, false);
      } else if (obj instanceof PDFArray) {
        const iccSafe = !kept && ctx === 'cs' && isIcc(obj);
        obj.asArray().forEach(v => walk(v, safe || iccSafe, ctx === 'cs' ? 'cs' : null, nav));
      } else if (obj instanceof PDFDict || obj instanceof PDFStream) {
        const dict = obj instanceof PDFStream ? obj.dict : obj;
        const dictSafe = safe || (!kept && safeAs(ctx, obj));
        for (const [k, value] of dict.entries()) {
          // A page's /Parent is the tree, handled above. Any other /Parent (a widget's field,
          // which holds its /V value) is followed on both sides.
          if (k === nm('Parent') && realLeaves.has(dict)) continue;
          walk(value, dictSafe, childCtx(ctx, k), NAV_KEYS.has(k));
        }
      }
    };
    walk(node, false, null, false);
    return { refs, pages, unreadable };
  };
  const pageRef = i => src.getPage(i).ref.tag;
  const redactedOrder = state.pageOrder.filter(isRedacted);
  const redactedRefs = new Set(), redactedPages = new Set(redactedOrder.map(pageRef));
  let redactedUnreadable = false;
  redactedOrder.forEach(i => {
    const { refs, unreadable } = reach(src.getPage(i).node, false);
    refs.forEach(r => redactedRefs.add(r));
    redactedUnreadable ||= unreadable;
  });
  // Fail closed: an object we cannot read could hide what a redacted page shares.
  const flatten = new Set(state.pageOrder.filter(i => {
    if (isRedacted(i) || redactedUnreadable) return true;
    const { refs, pages, unreadable } = reach(src.getPage(i).node, true);
    return unreadable || [...refs].some(r => redactedRefs.has(r)) || [...pages].some(p => redactedPages.has(p));
  }));
  // A link that survives on a kept page still drags its target page leaf into the copy (pdf-lib
  // drops /Parent but keeps every other key), so every flattened page is cut down first.
  // Only a direct, numbers-only MediaBox survives: an indirect box could itself point at content.
  flatten.forEach(i => {
    const page = src.getPage(i);
    let box = [0, 0, 612, 792]; // a malformed box: the stripped leaf is only a link target anyway
    try { const { x, y, width, height } = page.getMediaBox(); box = [x, y, x + width, y + height]; } catch (_) { /* keep default */ }
    page.node.keys().filter(key => key !== nm('Type') && key !== nm('Parent')).forEach(key => page.node.delete(key));
    page.node.set(nm('MediaBox'), src.context.obj(box));
  });
  const out = await PDFDocument.create();
  const keptOrder = state.pageOrder.filter(i => !flatten.has(i));
  const keptPages = await out.copyPages(src, keptOrder);
  const pjsDoc = await openPdfJsDoc(srcBytes);
  try {
    let keptIdx = 0;
    for (const origIdx of state.pageOrder){
      if (!flatten.has(origIdx)) { out.addPage(keptPages[keptIdx++]); continue; }
      const pjsPage = await pjsDoc.getPage(origIdx + 1);
      const canvas = document.createElement('canvas');
      try {
        const viewport = pjsPage.getViewport({ scale: RENDER_SCALE, rotation: pjsPage.rotate });
        canvas.width = Math.ceil(viewport.width);
        canvas.height = Math.ceil(viewport.height);
        const ctx = canvas.getContext('2d');
        await pjsPage.render({ canvasContext: ctx, viewport }).promise;
        ctx.fillStyle = '#000';
        (state.redactions[origIdx] || []).forEach(b=>{
          // Round outward so anti-aliased edges never leave a sliver of glyph visible.
          const k = RENDER_SCALE / b.scale;
          const x0 = Math.floor(b.x * k), y0 = Math.floor(b.y * k);
          ctx.fillRect(x0, y0, Math.ceil((b.x + b.width) * k) - x0, Math.ceil((b.y + b.height) * k) - y0);
        });
        const blob = await new Promise((resolve, reject) => {
          canvas.toBlob(b => (b ? resolve(b) : reject(new Error('Failed to encode redacted page.'))), 'image/png');
        });
        const img = await out.embedPng(await blob.arrayBuffer());
        const w = viewport.width / RENDER_SCALE, h = viewport.height / RENDER_SCALE;
        out.addPage([w, h]).drawImage(img, { x: 0, y: 0, width: w, height: h });
      } finally {
        canvas.width = 0;
        canvas.height = 0;
        if (typeof pjsPage.cleanup === 'function') pjsPage.cleanup();
      }
    }
  } finally {
    pjsDoc.destroy();
  }
  return out.save();
}

async function doExportPng(){
  if (typeof JSZip === 'undefined') {
    throw new Error('JSZip library failed to load. Please reload the page.');
  }
  const selectedOrder = state.pageOrder.filter(i => state.keepSet.has(i));
  if (!selectedOrder.length) throw new Error('Select at least one page to export.');

  const bytes = await getPdfBytesForRender();
  const pjsDoc = await openPdfJsDoc(bytes);
  const zip = new JSZip();

  try {
    const CONCURRENCY = Math.min(4, selectedOrder.length);
    let nextIdx = 0;
    const workers = Array.from({ length: CONCURRENCY }, async () => {
      while (nextIdx < selectedOrder.length) {
        const i = nextIdx++;
        const origIdx = selectedOrder[i];
        const pjsPage = await pjsDoc.getPage(origIdx + 1);
        const canvas = document.createElement('canvas');
        try {
          const viewport = pjsPage.getViewport({ scale: 2, rotation: pjsPage.rotate });
          canvas.width = Math.ceil(viewport.width);
          canvas.height = Math.ceil(viewport.height);
          await pjsPage.render({ canvasContext: canvas.getContext('2d'), viewport }).promise;
          const blob = await new Promise((resolve, reject) => {
            canvas.toBlob(b => (b ? resolve(b) : reject(new Error('Failed to encode PNG.'))), 'image/png');
          });
          zip.file(`page-${origIdx + 1}.png`, blob);
        } finally {
          canvas.width = 0;
          canvas.height = 0;
          if (typeof pjsPage.cleanup === 'function') pjsPage.cleanup();
        }
      }
    });
    await Promise.all(workers);
  } finally {
    pjsDoc.destroy();
  }
  return zip.generateAsync({ type: 'uint8array' });
}

async function decodeImageToPngBytes(file, rawBytes){
  const blob = new Blob([rawBytes], { type: file.type || 'image/webp' });
  const bitmap = await createImageBitmap(blob);
  const canvas = document.createElement('canvas');
  try {
    canvas.width = bitmap.width;
    canvas.height = bitmap.height;
    canvas.getContext('2d').drawImage(bitmap, 0, 0);
    const pngBlob = await new Promise((resolve, reject) => {
      canvas.toBlob(b => (b ? resolve(b) : reject(new Error(`Could not convert ${file.name} to PNG.`))), 'image/png');
    });
    return await pngBlob.arrayBuffer();
  } finally {
    bitmap.close();
    canvas.width = 0;
    canvas.height = 0;
  }
}

async function doImagesToPdf(){
  if (typeof PDFLib === 'undefined' || !PDFDocument) {
    throw new Error('PDF library failed to load. Please reload the page.');
  }
  const out = await PDFDocument.create();
  for (let i = 0; i < state.files.length; i++) {
    const file = state.files[i];
    const bytes = state.fileBytes[i];
    const name = file.name.toLowerCase();
    let img;
    if (file.type === 'image/png' || name.endsWith('.png')) {
      img = await out.embedPng(bytes);
    } else if (file.type === 'image/jpeg' || name.endsWith('.jpg') || name.endsWith('.jpeg')) {
      img = await out.embedJpg(bytes);
    } else if (file.type === 'image/webp' || name.endsWith('.webp')) {
      const pngBytes = await decodeImageToPngBytes(file, bytes);
      img = await out.embedPng(pngBytes);
    } else {
      throw new Error(`Unsupported image format: ${file.name}`);
    }
    const page = out.addPage([img.width, img.height]);
    page.drawImage(img, { x: 0, y: 0, width: img.width, height: img.height });
  }
  return out.save();
}

async function doEditText(){
  const flatEdits = [];
  Object.values(state.edits).forEach(pageEdits=>{
    Object.values(pageEdits).forEach(e=> flatEdits.push(e));
  });
  if (!flatEdits.length) throw new Error('No text was changed.');

  const form = new FormData();
  form.append('file', state.files[0]);
  form.append('edits', JSON.stringify(flatEdits));
  const res = await fetch(`${getBackendUrl()}/api/apply-edits`, { method:'POST', body: form, headers: { 'X-Requested-With': 'devshed-pdf' } });
  if (!res.ok){ const body = await res.json().catch(()=>({})); throw new Error(typeof body.detail === 'string' ? body.detail : `backend returned ${res.status}`); }
  const blob = await res.blob();
  return new Uint8Array(await blob.arrayBuffer());
}

// ---------- Result ----------
function showResult(bytes, filename, mime){
  if (!bytes || !bytes.length) {
    throw new Error('Generated output file is empty.');
  }
  if (state.lastBlobUrl) {
    const prevUrl = state.lastBlobUrl;
    setTimeout(() => URL.revokeObjectURL(prevUrl), 5000);
  }
  const blob = new Blob([bytes], {type:mime});
  const url = URL.createObjectURL(blob);
  state.lastBlobUrl = url;
  const kb = (blob.size / 1024).toFixed(1);
  $('resultText').textContent = `Your file is ready: ${filename} (${kb} KB)`;
  const dl = $('downloadBtn');
  dl.href = url;
  dl.download = filename;
  dl.onclick = null;
  showScreen('screen-result');
}

$('startOverBtn').addEventListener('click', ()=>{ resetState(); $('pageTitle').textContent='Browser PDF Tools'; buildHome(); showScreen('screen-home'); });

const sendToDoc2MdBtn = $('sendToDoc2MdBtn');
if (sendToDoc2MdBtn) {
  sendToDoc2MdBtn.addEventListener('click', ()=>{
    if (window.self !== window.top && window.DevShedHandoff && window.DevShedHandoff.openTool('doc2md')) {
      return;
    }
    const doc2mdUrl = '../doc2md-action/site/';
    const opened = window.open(doc2mdUrl, '_blank', 'noopener,noreferrer');
    const statusEl = $('workspaceStatus');
    statusEl.textContent = opened
      ? 'Opened Doc2MD in a new tab — upload your PDF there to convert it to Markdown. '
      : 'Popup blocked — open Doc2MD directly: ';
    const link = document.createElement('a');
    link.href = doc2mdUrl;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.textContent = 'Open Doc2MD';
    statusEl.appendChild(link);
  });
}
