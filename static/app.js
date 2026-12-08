const form = document.getElementById("job-form");
const fileInput = document.getElementById("file-input");
const selectedFile = document.getElementById("selected-file");
const dropzone = document.getElementById("dropzone");
const modeSelect = document.getElementById("mode");
const modelList = document.getElementById("models-list");
const connectionNote = document.getElementById("connection-note");
const refreshButton = document.getElementById("refresh-models");
const startButton = document.getElementById("start-button");
const startLabel = document.getElementById("start-label");
const progressPanel = document.getElementById("progress-panel");
const progressFill = document.getElementById("progress-fill");
const progressPercent = document.getElementById("progress-percent");
const phaseLabel = document.getElementById("phase-label");
const jobTitle = document.getElementById("job-title");
const jobMessage = document.getElementById("job-message");
const jobStatus = document.getElementById("job-status");
const logList = document.getElementById("log-list");
const logCount = document.getElementById("log-count");
const downloadRow = document.getElementById("download-row");
const downloadMain = document.getElementById("download-main");
const downloadReport = document.getElementById("download-report");
const cancelButton = document.getElementById("cancel-button");
const deleteButton = document.getElementById("delete-button");
const toast = document.getElementById("toast");
const dpi = document.getElementById("ocr-dpi");
const dpiValue = document.getElementById("ocr-dpi-value");
const glossarySelect = document.getElementById("glossary-name");

let activeJobId = null;
let timer = null;
let lastLogCount = -1;
let activeMode = "translate";

function notify(message) {
  toast.textContent = message;
  toast.classList.add("show");
  clearTimeout(notify.timer);
  notify.timer = setTimeout(() => toast.classList.remove("show"), 3300);
}
async function readJson(response) {
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || data.error || "A apărut o eroare.");
  return data;
}
function toggleModeFields() {
  const mode = modeSelect.value;
  document.getElementById("quality-options").classList.toggle("hidden", mode !== "translate");
  document.getElementById("metadata-fields").classList.toggle("hidden", mode !== "translate");
  document.getElementById("retranslate-field").classList.toggle("hidden", mode !== "translate");
  document.getElementById("glossary-field").classList.toggle("hidden", mode !== "translate");
  startLabel.textContent = mode === "glossary" ? "Generează glosarul" : mode === "extract" ? "Extrage Markdown" : "Pornește traducerea";
}
async function loadGlossaries() {
  try {
    const response = await fetch("/api/glossaries");
    const data = await readJson(response);
    const previous = glossarySelect.value;
    glossarySelect.replaceChildren();
    const automatic = document.createElement("option");
    automatic.value = "";
    automatic.textContent = "Fără glosar / detectare automată după nume";
    glossarySelect.appendChild(automatic);
    (data.glossaries || []).forEach(name => {
      const option = document.createElement("option");
      option.value = name;
      option.textContent = name;
      glossarySelect.appendChild(option);
    });
    if (previous) glossarySelect.value = previous;
  } catch (error) {
    notify(error.message);
  }
}
async function refreshModels() {
  refreshButton.disabled = true;
  refreshButton.textContent = "Verific...";
  connectionNote.replaceChildren();
  const dot = document.createElement("i");
  dot.className = "muted";
  const label = document.createElement("span");
  label.textContent = "Contactez serverul Ollama local...";
  connectionNote.append(dot, label);
  try {
    const response = await fetch("/api/models");
    const data = await readJson(response);
    modelList.replaceChildren();
    (data.models || []).forEach(name => {
      const option = document.createElement("option");
      option.value = name;
      modelList.appendChild(option);
    });
    connectionNote.replaceChildren();
    const status = document.createElement("i");
    const message = document.createElement("span");
    status.className = data.ok ? "" : "muted";
    message.textContent = data.ok
      ? "Ollama conectat · " + data.models.length + " modele locale"
      : data.error || "Ollama nu este disponibil.";
    connectionNote.append(status, message);
  } catch (error) {
    connectionNote.textContent = error.message;
  } finally {
    refreshButton.disabled = false;
    refreshButton.textContent = "Verifică Ollama ↗";
  }
}
function showFile(file) {
  selectedFile.textContent = file ? file.name + " · " + (file.size / 1048576).toFixed(2) + " MB" : "Niciun document selectat";
}
fileInput.addEventListener("change", () => showFile(fileInput.files && fileInput.files[0]));
["dragenter", "dragover"].forEach(name => dropzone.addEventListener(name, event => {
  event.preventDefault(); dropzone.classList.add("drag-over");
}));
["dragleave", "drop"].forEach(name => dropzone.addEventListener(name, event => {
  event.preventDefault(); dropzone.classList.remove("drag-over");
}));
dropzone.addEventListener("drop", event => {
  const files = event.dataTransfer && event.dataTransfer.files;
  if (files && files.length) { fileInput.files = files; showFile(files[0]); }
});
dpi.addEventListener("input", () => { dpiValue.textContent = dpi.value + " DPI"; });
modeSelect.addEventListener("change", toggleModeFields);

function renderLogs(logs) {
  if (!Array.isArray(logs) || logs.length === lastLogCount) return;
  lastLogCount = logs.length;
  logList.replaceChildren();
  logs.slice(-100).forEach(entry => {
    const row = document.createElement("div");
    row.className = "log-line";
    const time = document.createElement("span");
    time.className = "log-time";
    time.textContent = entry.time || "";
    const text = document.createElement("span");
    text.className = "log-text";
    text.textContent = entry.message || "";
    row.append(time, text);
    logList.appendChild(row);
  });
  logCount.textContent = logs.length + " mesaje";
  logList.scrollTop = logList.scrollHeight;
}
function setCompleted(job) {
  const labels = { queued: "În așteptare", running: "În lucru", completed: "Finalizat", failed: "Eroare", cancelled: "Anulat" };
  jobStatus.textContent = labels[job.status] || job.status;
  if (job.status === "completed") {
    cancelButton.classList.add("hidden");
    deleteButton.classList.remove("hidden");
    downloadRow.classList.remove("hidden");
    downloadReport.classList.add("hidden");
    if (job.mode === "translate") {
      downloadMain.href = "/api/jobs/" + activeJobId + "/download/epub";
      downloadMain.innerHTML = "Descarcă EPUB <b>↓</b>";
      if (job.error) jobMessage.textContent = job.error;
      downloadReport.href = "/api/jobs/" + activeJobId + "/download/report";
      downloadReport.classList.remove("hidden");
    } else if (job.mode === "glossary") {
      downloadMain.href = "/api/jobs/" + activeJobId + "/download/glossary";
      downloadMain.innerHTML = "Descarcă glossary.json <b>↓</b>";
      loadGlossaries();
    } else {
      downloadMain.href = "/api/jobs/" + activeJobId + "/download/markdown";
      downloadMain.innerHTML = "Descarcă Markdown ZIP <b>↓</b>";
    }
    startButton.disabled = false;
    toggleModeFields();
    return true;
  }
  if (job.status === "failed" || job.status === "cancelled") {
    cancelButton.classList.add("hidden");
    deleteButton.classList.remove("hidden");
    if (job.error) jobMessage.textContent = job.error;
    startButton.disabled = false;
    toggleModeFields();
    return true;
  }
  cancelButton.classList.remove("hidden");
  startButton.disabled = true;
  return false;
}
async function poll() {
  if (!activeJobId) return;
  try {
    const response = await fetch("/api/jobs/" + activeJobId);
    const job = await readJson(response);
    jobTitle.textContent = job.filename || "Document în procesare";
    jobMessage.textContent = job.error || job.message || "";
    progressFill.style.width = (job.progress || 0) + "%";
    progressPercent.textContent = (job.progress || 0) + "%";
    phaseLabel.textContent = job.phase || "Procesare";
    renderLogs(job.logs || []);
    if (setCompleted(job)) { clearTimeout(timer); return; }
  } catch (error) {
    notify(error.message);
    startButton.disabled = false;
    clearTimeout(timer);
    return;
  }
  timer = setTimeout(poll, 1200);
}
form.addEventListener("submit", async event => {
  event.preventDefault();
  if (!fileInput.files || !fileInput.files.length) { notify("Alege un PDF sau EPUB."); return; }
  const formData = new FormData(form);
  formData.set("audit", form.querySelector('[name="audit"]').checked ? "true" : "false");
  formData.set("audit_think", form.querySelector('[name="audit_think"]').checked ? "true" : "false");
  formData.set("think", form.querySelector('[name="think"]').checked ? "true" : "false");
  formData.set("rights_confirmed", form.querySelector('[name="rights_confirmed"]').checked ? "true" : "false");
  activeMode = modeSelect.value;
  startButton.disabled = true;
  startLabel.textContent = "Se inițializează...";
  try {
    const response = await fetch("/api/jobs", { method: "POST", body: formData });
    const data = await readJson(response);
    activeJobId = data.job_id;
    lastLogCount = -1;
    progressPanel.classList.remove("hidden");
    progressPanel.scrollIntoView({ behavior: "smooth", block: "start" });
    progressFill.style.width = "0%";
    progressPercent.textContent = "0%";
    phaseLabel.textContent = "În coadă";
    jobTitle.textContent = fileInput.files[0].name;
    jobMessage.textContent = "Document primit.";
    jobStatus.textContent = "În așteptare";
    logList.replaceChildren();
    downloadRow.classList.add("hidden");
    cancelButton.classList.remove("hidden");
    deleteButton.classList.add("hidden");
    notify("Procesarea a pornit.");
    poll();
  } catch (error) {
    notify(error.message);
    startButton.disabled = false;
    toggleModeFields();
  }
});
cancelButton.addEventListener("click", async () => {
  if (!activeJobId) return;
  try {
    await readJson(await fetch("/api/jobs/" + activeJobId + "/cancel", { method: "POST" }));
    notify("Cerere de anulare trimisă.");
  } catch (error) { notify(error.message); }
});
deleteButton.addEventListener("click", async () => {
  if (!activeJobId) return;
  try {
    await readJson(await fetch("/api/jobs/" + activeJobId, { method: "DELETE" }));
    activeJobId = null;
    progressPanel.classList.add("hidden");
    startButton.disabled = false;
    toggleModeFields();
    notify("Jobul și fișierele temporare au fost șterse.");
  } catch (error) { notify(error.message); }
});
refreshButton.addEventListener("click", refreshModels);
refreshModels();
loadGlossaries();
toggleModeFields();
