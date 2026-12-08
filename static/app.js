const form = document.getElementById("job-form");
const fileInput = document.getElementById("file-input");
const selectedFile = document.getElementById("selected-file");
const dropzone = document.getElementById("dropzone");
const refreshButton = document.getElementById("refresh-models");
const connectionNote = document.getElementById("connection-note");
const modelList = document.getElementById("available-models");
const startButton = document.getElementById("start-button");
const progressPanel = document.getElementById("progress-panel");
const progressFill = document.getElementById("progress-fill");
const progressPercent = document.getElementById("progress-percent");
const phaseLabel = document.getElementById("phase-label");
const jobTitle = document.getElementById("job-title");
const jobMessage = document.getElementById("job-message");
const jobStatus = document.getElementById("job-status");
const logList = document.getElementById("log-list");
const logCount = document.getElementById("log-count");
const cancelButton = document.getElementById("cancel-button");
const deleteButton = document.getElementById("delete-button");
const downloadRow = document.getElementById("download-row");
const resultSummary = document.getElementById("result-summary");
const issueListWrap = document.getElementById("issue-list-wrap");
const toast = document.getElementById("toast");

let activeJobId = null;
let pollHandle = null;
let lastLogCount = 0;

function showToast(message) {
  toast.textContent = message;
  toast.classList.add("show");
  window.clearTimeout(showToast.timer);
  showToast.timer = window.setTimeout(function () {
    toast.classList.remove("show");
  }, 3200);
}

async function responseJson(response) {
  const data = await response.json().catch(function () { return {}; });
  if (!response.ok) {
    throw new Error(data.detail || data.error || "A apărut o eroare.");
  }
  return data;
}

async function refreshModels() {
  refreshButton.disabled = true;
  refreshButton.textContent = "Verific...";
  connectionNote.innerHTML = '<span class="status-dot muted"></span><span>Contactez Ollama local...</span>';
  try {
    const response = await fetch("/api/models");
    const data = await responseJson(response);
    modelList.replaceChildren();
    (data.models || []).forEach(function (name) {
      const option = document.createElement("option");
      option.value = name;
      modelList.appendChild(option);
    });
    if (data.ok) {
      connectionNote.innerHTML = "";
      const dot = document.createElement("span");
      dot.className = "status-dot";
      const text = document.createElement("span");
      text.textContent = "Ollama conectat · " + data.models.length + " modele locale detectate";
      connectionNote.append(dot, text);
      if (data.models.length === 0) {
        text.textContent = "Ollama este pornit, dar nu are modele instalate.";
      }
    } else {
      connectionNote.innerHTML = "";
      const dot = document.createElement("span");
      dot.className = "status-dot muted";
      const text = document.createElement("span");
      text.textContent = data.error || "Ollama nu este disponibil.";
      connectionNote.append(dot, text);
    }
  } catch (error) {
    connectionNote.textContent = error.message;
  } finally {
    refreshButton.disabled = false;
    refreshButton.textContent = "Verifică Ollama ↗";
  }
}

function showFile(file) {
  if (!file) {
    selectedFile.textContent = "Niciun fișier selectat";
    return;
  }
  const sizeMb = (file.size / (1024 * 1024)).toFixed(2);
  selectedFile.textContent = file.name + " · " + sizeMb + " MB";
}

fileInput.addEventListener("change", function () {
  showFile(fileInput.files && fileInput.files[0]);
});

["dragenter", "dragover"].forEach(function (eventName) {
  dropzone.addEventListener(eventName, function (event) {
    event.preventDefault();
    dropzone.classList.add("drag-over");
  });
});
["dragleave", "drop"].forEach(function (eventName) {
  dropzone.addEventListener(eventName, function (event) {
    event.preventDefault();
    dropzone.classList.remove("drag-over");
  });
});
dropzone.addEventListener("drop", function (event) {
  const files = event.dataTransfer && event.dataTransfer.files;
  if (files && files.length) {
    fileInput.files = files;
    showFile(files[0]);
  }
});

function renderLogs(logs) {
  if (!Array.isArray(logs)) return;
  if (logs.length === lastLogCount) return;
  lastLogCount = logs.length;
  logList.replaceChildren();
  logs.slice(-70).forEach(function (entry) {
    const row = document.createElement("div");
    row.className = "log-line";
    const time = document.createElement("span");
    time.className = "log-time";
    time.textContent = entry.time || "";
    const message = document.createElement("span");
    message.className = "log-message";
    message.textContent = entry.message || "";
    row.append(time, message);
    logList.appendChild(row);
  });
  logCount.textContent = logs.length + " mesaje";
  logList.scrollTop = logList.scrollHeight;
}

function renderIssues(issues) {
  const host = document.getElementById("issue-list");
  host.replaceChildren();
  if (!Array.isArray(issues) || issues.length === 0) {
    issueListWrap.classList.add("hidden");
    return;
  }
  issueListWrap.classList.remove("hidden");
  issues.forEach(function (issue) {
    const card = document.createElement("div");
    card.className = "issue-card";
    const meta = document.createElement("div");
    meta.className = "issue-meta";
    meta.textContent = "Paragraful " + issue.paragraph + " · " + issue.severity + " · " + issue.category;
    const reason = document.createElement("p");
    reason.textContent = issue.reason || "Problemă semnalată de verificator.";
    card.append(meta, reason);
    if (issue.suggestion) {
      const suggestion = document.createElement("p");
      suggestion.textContent = "Sugestie: " + issue.suggestion;
      card.appendChild(suggestion);
    }
    host.appendChild(card);
  });
}

function setTerminalState(job) {
  const statusLabels = {
    queued: "În așteptare",
    running: "În lucru",
    completed: "Finalizat",
    failed: "Eroare",
    cancelled: "Anulat"
  };
  jobStatus.textContent = statusLabels[job.status] || job.status;
  if (job.status === "completed") {
    cancelButton.classList.add("hidden");
    deleteButton.classList.remove("hidden");
    downloadRow.classList.remove("hidden");
    resultSummary.classList.remove("hidden");
    const counts = job.issue_counts || {};
    document.getElementById("issue-high").textContent = counts.high || 0;
    document.getElementById("issue-medium").textContent = counts.medium || 0;
    document.getElementById("issue-low").textContent = counts.low || 0;
    document.getElementById("revision-count").textContent = job.revisions_done || 0;
    document.getElementById("download-docx").href = "/api/jobs/" + activeJobId + "/download/docx";
    document.getElementById("download-txt").href = "/api/jobs/" + activeJobId + "/download/txt";
    document.getElementById("download-report").href = "/api/jobs/" + activeJobId + "/download/report";
    renderIssues(job.issues || []);
    startButton.disabled = false;
    startButton.querySelector("span").textContent = "Pornește altă traducere";
    return true;
  }
  if (job.status === "failed" || job.status === "cancelled") {
    cancelButton.classList.add("hidden");
    deleteButton.classList.remove("hidden");
    if (job.error) jobMessage.textContent = job.error;
    startButton.disabled = false;
    startButton.querySelector("span").textContent = "Încearcă altă traducere";
    return true;
  }
  cancelButton.classList.remove("hidden");
  startButton.disabled = true;
  return false;
}

async function pollJob() {
  if (!activeJobId) return;
  try {
    const response = await fetch("/api/jobs/" + activeJobId);
    const job = await responseJson(response);
    jobTitle.textContent = job.filename || "Document în procesare";
    jobMessage.textContent = job.error || job.message || "";
    jobStatus.textContent = job.status || "În lucru";
    progressFill.style.width = (job.progress || 0) + "%";
    progressPercent.textContent = (job.progress || 0) + "%";
    phaseLabel.textContent = job.phase || "Procesare";
    renderLogs(job.logs || []);
    const terminal = setTerminalState(job);
    if (terminal) {
      window.clearTimeout(pollHandle);
      return;
    }
  } catch (error) {
    showToast(error.message);
    window.clearTimeout(pollHandle);
    startButton.disabled = false;
  }
  pollHandle = window.setTimeout(pollJob, 1400);
}

form.addEventListener("submit", async function (event) {
  event.preventDefault();
  if (!fileInput.files || !fileInput.files.length) {
    showToast("Alege mai întâi un document.");
    return;
  }
  const formData = new FormData(form);
  formData.set("rights_confirmed", form.querySelector('[name="rights_confirmed"]').checked ? "true" : "false");
  startButton.disabled = true;
  startButton.querySelector("span").textContent = "Se inițializează...";
  try {
    const response = await fetch("/api/jobs", { method: "POST", body: formData });
    const data = await responseJson(response);
    activeJobId = data.job_id;
    lastLogCount = 0;
    progressPanel.classList.remove("hidden");
    progressPanel.scrollIntoView({ behavior: "smooth", block: "start" });
    progressFill.style.width = "0%";
    progressPercent.textContent = "0%";
    phaseLabel.textContent = "În coadă";
    jobTitle.textContent = fileInput.files[0].name;
    jobMessage.textContent = "Documentul a fost primit.";
    jobStatus.textContent = "În așteptare";
    logList.replaceChildren();
    downloadRow.classList.add("hidden");
    resultSummary.classList.add("hidden");
    issueListWrap.classList.add("hidden");
    cancelButton.classList.remove("hidden");
    deleteButton.classList.add("hidden");
    showToast("Traducerea a pornit.");
    pollJob();
  } catch (error) {
    showToast(error.message);
    startButton.disabled = false;
    startButton.querySelector("span").textContent = "Pornește traducerea";
  }
});

cancelButton.addEventListener("click", async function () {
  if (!activeJobId) return;
  cancelButton.disabled = true;
  try {
    const response = await fetch("/api/jobs/" + activeJobId + "/cancel", { method: "POST" });
    await responseJson(response);
    jobMessage.textContent = "Anularea va fi aplicată după cererea curentă către model.";
    showToast("Cerere de anulare trimisă.");
  } catch (error) {
    showToast(error.message);
  } finally {
    cancelButton.disabled = false;
  }
});

deleteButton.addEventListener("click", async function () {
  if (!activeJobId) return;
  try {
    const response = await fetch("/api/jobs/" + activeJobId, { method: "DELETE" });
    await responseJson(response);
    activeJobId = null;
    progressPanel.classList.add("hidden");
    startButton.disabled = false;
    startButton.querySelector("span").textContent = "Pornește traducerea";
    showToast("Jobul și fișierele locale au fost șterse.");
  } catch (error) {
    showToast(error.message);
  }
});

refreshButton.addEventListener("click", refreshModels);
refreshModels();
