"use strict";

const body = document.body;
const tandoorBase = body.dataset.tandoorBase || "";
const playlistEnabled = body.dataset.playlistEnabled === "true";
const activeJobKey = "yt-tandoor-active-job";

const elements = {
  me: document.getElementById("me-user"),
  themeButton: document.getElementById("theme-button"),
  importForm: document.getElementById("import-form"),
  importButton: document.getElementById("import-button"),
  url: document.getElementById("video-url"),
  urlHelp: document.getElementById("url-help"),
  preview: document.getElementById("video-preview"),
  previewImage: document.getElementById("preview-image"),
  previewTitle: document.getElementById("preview-title"),
  previewMeta: document.getElementById("preview-meta"),
  progressPanel: document.getElementById("progress-panel"),
  progressStep: document.getElementById("progress-step"),
  progressPhase: document.getElementById("progress-phase"),
  progressValue: document.getElementById("progress-value"),
  progressTrack: document.getElementById("progress-track"),
  progressBar: document.getElementById("progress-bar"),
  reviewPanel: document.getElementById("review-panel"),
  reviewForm: document.getElementById("review-form"),
  reviewSource: document.getElementById("review-source"),
  titleOriginal: document.getElementById("recipe-title-original"),
  titleEnglish: document.getElementById("recipe-title-en"),
  description: document.getElementById("recipe-description"),
  ingredients: document.getElementById("recipe-ingredients"),
  steps: document.getElementById("recipe-steps"),
  servings: document.getElementById("recipe-servings"),
  tags: document.getElementById("recipe-tags"),
  warnings: document.getElementById("review-warnings"),
  warningList: document.getElementById("review-warning-list"),
  saveButton: document.getElementById("save-button"),
  cancelButton: document.getElementById("cancel-button"),
  notice: document.getElementById("notice"),
  noticeTitle: document.getElementById("notice-title"),
  noticeBody: document.getElementById("notice-body"),
  noticeAction: document.getElementById("notice-action"),
  activityList: document.getElementById("activity-list"),
  activityEmpty: document.getElementById("activity-empty"),
  refreshButton: document.getElementById("refresh-button"),
  playlistForm: document.getElementById("playlist-form"),
  playlistUrl: document.getElementById("playlist-url"),
  playlistButton: document.getElementById("playlist-button"),
  statTotal: document.getElementById("stat-total"),
  statToday: document.getElementById("stat-today"),
  statUsers: document.getElementById("stat-users"),
  statSuccess: document.getElementById("stat-success"),
};

let currentUser = "unknown";
let currentJobId = null;
let currentDraft = null;
let previewTimer = null;
let previewController = null;
let previewSequence = 0;
let pollTimer = null;
let pollFailures = 0;


class ApiError extends Error {
  constructor(message, status, code, retryable) {
    super(message);
    this.status = status;
    this.code = code;
    this.retryable = retryable;
  }
}


async function fetchJson(url, options = {}) {
  const response = await fetch(url, { cache: "no-store", ...options });
  let data;
  try {
    data = await response.json();
  } catch {
    throw new ApiError("The server returned an unreadable response.", response.status, "bad_response", true);
  }
  if (!response.ok || data.ok === false) {
    throw new ApiError(
      data.error || "The request failed.",
      response.status,
      data.code || "request_failed",
      Boolean(data.retryable),
    );
  }
  return data;
}


function safeHttpUrl(value, allowedHosts = null) {
  try {
    const parsed = new URL(value);
    if (!['http:', 'https:'].includes(parsed.protocol)) return null;
    if (allowedHosts && !allowedHosts.some((host) => parsed.hostname === host || parsed.hostname.endsWith(`.${host}`))) {
      return null;
    }
    return parsed.href;
  } catch {
    return null;
  }
}


function clearNode(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
}


function showNotice(kind, title, message, action = null) {
  elements.notice.className = `notice ${kind || ""}`.trim();
  elements.notice.hidden = false;
  elements.noticeTitle.textContent = title || "";
  elements.noticeBody.textContent = message || "";
  clearNode(elements.noticeAction);
  if (action && action.url && action.label) {
    const safe = safeHttpUrl(action.url);
    if (safe) {
      const link = document.createElement("a");
      link.href = safe;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = action.label;
      elements.noticeAction.appendChild(link);
    }
  }
}


function hideNotice() {
  elements.notice.hidden = true;
  elements.notice.className = "notice";
  elements.noticeTitle.textContent = "";
  elements.noticeBody.textContent = "";
  clearNode(elements.noticeAction);
}


function applyTheme(theme) {
  let resolved = theme;
  if (theme === "auto") {
    resolved = window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }
  document.documentElement.dataset.theme = resolved;
  const labels = { auto: "Theme: Auto", dark: "Theme: Dark", light: "Theme: Light" };
  elements.themeButton.title = labels[theme] || labels.auto;
  elements.themeButton.setAttribute("aria-label", labels[theme] || labels.auto);
}


function cycleTheme() {
  const current = localStorage.getItem("theme") || "auto";
  const next = current === "auto" ? "dark" : current === "dark" ? "light" : "auto";
  localStorage.setItem("theme", next);
  applyTheme(next);
}


function setImportBusy(busy) {
  elements.importButton.disabled = busy;
  elements.url.disabled = busy;
  elements.importButton.textContent = busy ? "Extracting…" : "Extract recipe";
}


function setProgress(job) {
  const value = Math.max(0, Math.min(Number(job.progress) || 0, 100));
  elements.progressPanel.hidden = false;
  elements.progressStep.textContent = job.status === "saving" ? "Step 3" : "Working";
  elements.progressPhase.textContent = job.phase || "Working";
  elements.progressValue.textContent = `${value}%`;
  elements.progressBar.style.width = `${value}%`;
  elements.progressTrack.setAttribute("aria-valuenow", String(value));
}


function splitLines(value) {
  return String(value || "")
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
}


function splitTags(value) {
  return String(value || "")
    .split(/[\n,]/)
    .map((item) => item.trim())
    .filter(Boolean);
}


function renderWarnings(warnings) {
  clearNode(elements.warningList);
  const list = Array.isArray(warnings) ? warnings.filter((item) => typeof item === "string" && item.trim()) : [];
  elements.warnings.hidden = list.length === 0;
  list.forEach((warning) => {
    const item = document.createElement("li");
    item.textContent = warning;
    elements.warningList.appendChild(item);
  });
}


function renderReview(job) {
  currentDraft = job.draft || {};
  elements.titleOriginal.value = currentDraft.title_original || "";
  elements.titleEnglish.value = currentDraft.title_en || "";
  elements.description.value = currentDraft.description_en || "";
  elements.ingredients.value = Array.isArray(currentDraft.ingredients_en) ? currentDraft.ingredients_en.join("\n") : "";
  elements.steps.value = Array.isArray(currentDraft.steps_en) ? currentDraft.steps_en.join("\n") : "";
  elements.servings.value = currentDraft.servings || "";
  elements.tags.value = Array.isArray(currentDraft.tags) ? currentDraft.tags.join(", ") : "";
  const sourceParts = [job.source_language, job.transcript_source].filter(Boolean);
  elements.reviewSource.textContent = sourceParts.join(" · ") || "Source analyzed";
  renderWarnings([...(job.warnings || []), ...(currentDraft.warnings || [])]);
  elements.reviewPanel.hidden = false;
  elements.progressPanel.hidden = true;
  setImportBusy(false);
  elements.reviewPanel.scrollIntoView({ behavior: "smooth", block: "start" });
}


function finishJob(job) {
  currentJobId = null;
  currentDraft = null;
  localStorage.removeItem(activeJobKey);
  clearTimeout(pollTimer);
  elements.progressPanel.hidden = true;
  elements.reviewPanel.hidden = true;
  setImportBusy(false);
  if (job.status === "success") {
    elements.preview.hidden = true;
    elements.url.value = "";
    const warningText = Array.isArray(job.warnings) && job.warnings.length
      ? ` ${job.warnings.join(" ")}`
      : "";
    showNotice(
      warningText ? "warning" : "success",
      job.phase === "Already imported" ? "Already in Tandoor" : "Recipe saved",
      `${job.recipe_name || "Your recipe is ready."}${warningText}`,
      { url: job.recipe_url, label: "Open recipe in Tandoor →" },
    );
    refreshDashboard();
  } else if (job.status === "cancelled") {
    showNotice("warning", "Draft discarded", "Nothing was sent to Tandoor.");
  } else {
    showNotice("error", "Import failed", job.error || "The import could not be completed.");
    refreshDashboard();
  }
}


async function pollJob() {
  if (!currentJobId) return;
  try {
    const data = await fetchJson(`/api/jobs/${encodeURIComponent(currentJobId)}`);
    pollFailures = 0;
    const job = data.job;
    if (["queued", "running", "saving"].includes(job.status)) {
      setProgress(job);
      setImportBusy(true);
      pollTimer = window.setTimeout(pollJob, 1000);
      return;
    }
    if (job.status === "awaiting_review") {
      renderReview(job);
      return;
    }
    finishJob(job);
  } catch (error) {
    pollFailures += 1;
    if (error.status === 404) {
      currentJobId = null;
      localStorage.removeItem(activeJobKey);
      setImportBusy(false);
      elements.progressPanel.hidden = true;
      showNotice("error", "Import status expired", "Start the import again to continue.");
      return;
    }
    if (pollFailures < 8) {
      elements.progressPhase.textContent = "Reconnecting to import…";
      pollTimer = window.setTimeout(pollJob, Math.min(1000 * pollFailures, 5000));
      return;
    }
    setImportBusy(false);
    showNotice("error", "Connection lost", "The server may still be working. Reload this page to resume status.");
  }
}


async function startImport(event) {
  event.preventDefault();
  hideNotice();
  if (currentJobId) {
    showNotice("warning", "Import already active", "Wait for the current import or review its draft first.");
    return;
  }
  const url = elements.url.value.trim();
  if (!url) {
    showNotice("error", "Video URL required", "Paste a YouTube video link first.");
    elements.url.focus();
    return;
  }
  setImportBusy(true);
  elements.reviewPanel.hidden = true;
  elements.progressPanel.hidden = false;
  setProgress({ status: "queued", phase: "Submitting video", progress: 1 });
  const form = new FormData();
  form.append("url", url);
  try {
    const data = await fetchJson("/api/imports", { method: "POST", body: form });
    currentJobId = data.job_id;
    localStorage.setItem(activeJobKey, currentJobId);
    pollFailures = 0;
    pollJob();
  } catch (error) {
    setImportBusy(false);
    elements.progressPanel.hidden = true;
    showNotice("error", "Could not start import", error.message || "Please try again.");
  }
}


async function confirmReview(event) {
  event.preventDefault();
  if (!currentJobId || !currentDraft) return;
  const recipe = {
    title_original: elements.titleOriginal.value.trim(),
    title_en: elements.titleEnglish.value.trim(),
    description_en: elements.description.value.trim(),
    ingredients_en: splitLines(elements.ingredients.value),
    steps_en: splitLines(elements.steps.value),
    tags: splitTags(elements.tags.value),
    source_language: currentDraft.source_language || "",
    servings: elements.servings.value.trim(),
    confidence: Number(currentDraft.confidence) || 0.5,
    warnings: Array.isArray(currentDraft.warnings) ? currentDraft.warnings : [],
  };
  if (!recipe.title_original || !recipe.ingredients_en.length || !recipe.steps_en.length) {
    showNotice("error", "Recipe needs more detail", "Add a title, at least one ingredient, and at least one cooking step.");
    return;
  }
  elements.saveButton.disabled = true;
  elements.cancelButton.disabled = true;
  hideNotice();
  try {
    await fetchJson(`/api/jobs/${encodeURIComponent(currentJobId)}/confirm`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ recipe }),
    });
    elements.reviewPanel.hidden = true;
    setImportBusy(true);
    setProgress({ status: "saving", phase: "Saving reviewed recipe", progress: 82 });
    pollFailures = 0;
    pollJob();
  } catch (error) {
    showNotice("error", "Could not save recipe", error.message || "Please try again.");
  } finally {
    elements.saveButton.disabled = false;
    elements.cancelButton.disabled = false;
  }
}


async function cancelReview() {
  if (!currentJobId) return;
  elements.cancelButton.disabled = true;
  try {
    await fetchJson(`/api/jobs/${encodeURIComponent(currentJobId)}/cancel`, { method: "POST" });
    finishJob({ status: "cancelled" });
  } catch (error) {
    showNotice("error", "Could not discard draft", error.message || "Please try again.");
  } finally {
    elements.cancelButton.disabled = false;
  }
}


async function importPlaylist(event) {
  event.preventDefault();
  if (!playlistEnabled || !elements.playlistForm) return;
  if (currentJobId) {
    showNotice("warning", "Import already active", "Finish the current video before starting a playlist.");
    return;
  }
  const url = elements.playlistUrl.value.trim();
  if (!url) {
    elements.playlistUrl.focus();
    return;
  }
  hideNotice();
  elements.playlistButton.disabled = true;
  elements.playlistUrl.disabled = true;
  elements.playlistButton.textContent = "Importing playlist…";
  showNotice(
    "warning",
    "Playlist import running",
    "Keep this page open. Recipes are validated and saved one at a time without the review screen.",
  );
  const form = new FormData();
  form.append("url", url);
  try {
    const response = await fetch("/import_playlist", { method: "POST", body: form, cache: "no-store" });
    const data = await response.json();
    if (!response.ok) {
      throw new ApiError(data.error || "The playlist could not be imported.", response.status, data.code, data.retryable);
    }
    const imported = Array.isArray(data.imported) ? data.imported.length : 0;
    const skipped = Array.isArray(data.skipped) ? data.skipped.length : 0;
    const failed = Array.isArray(data.failed) ? data.failed.length : 0;
    const message = `${imported} imported, ${skipped} already present, ${failed} failed.`;
    showNotice(failed ? "warning" : "success", failed ? "Playlist partially imported" : "Playlist imported", message);
    refreshDashboard();
  } catch (error) {
    showNotice("error", "Playlist import failed", error.message || "Please try again.");
  } finally {
    elements.playlistButton.disabled = false;
    elements.playlistUrl.disabled = false;
    elements.playlistButton.textContent = "Import playlist";
  }
}


async function previewVideo(sequence) {
  const url = elements.url.value.trim();
  if (!url || !/youtu(?:\.be|be\.com)/i.test(url)) {
    elements.preview.hidden = true;
    elements.urlHelp.textContent = "Works with regular videos, Shorts, Live recordings, mobile links, and youtu.be links.";
    return;
  }
  if (previewController) previewController.abort();
  previewController = new AbortController();
  const form = new FormData();
  form.append("url", url);
  elements.urlHelp.textContent = "Checking video…";
  try {
    const data = await fetchJson("/api/preview", {
      method: "POST",
      body: form,
      signal: previewController.signal,
    });
    if (sequence !== previewSequence) return;
    elements.previewImage.src = data.thumbnail || "";
    elements.previewImage.hidden = !data.thumbnail;
    elements.previewTitle.textContent = data.title || "YouTube video";
    elements.previewMeta.textContent = [data.uploader, data.language, data.duration].filter(Boolean).join(" · ");
    elements.preview.hidden = false;
    elements.urlHelp.textContent = "Video found. Extract when you are ready.";
  } catch (error) {
    if (error.name === "AbortError" || sequence !== previewSequence) return;
    elements.preview.hidden = true;
    elements.urlHelp.textContent = error.message || "This video could not be previewed.";
  }
}


function schedulePreview() {
  hideNotice();
  previewSequence += 1;
  const sequence = previewSequence;
  clearTimeout(previewTimer);
  previewTimer = window.setTimeout(() => previewVideo(sequence), 650);
}


function activityStatus(status) {
  if (status === "ok") return ["Complete", "ok"];
  if (status === "cancelled") return ["Cancelled", "cancelled"];
  return ["Failed", "error"];
}


function renderActivity(rows) {
  clearNode(elements.activityList);
  const items = Array.isArray(rows) ? rows : [];
  elements.activityEmpty.hidden = items.length !== 0;
  const youtubeHosts = ["youtube.com", "youtu.be"];
  items.forEach((row) => {
    const card = document.createElement("article");
    card.className = `activity-item${row.user === currentUser ? " mine" : ""}`;
    const top = document.createElement("div");
    top.className = "activity-top";
    const content = document.createElement("div");
    const title = document.createElement("h3");
    title.className = "activity-title";
    title.textContent = row.recipe_name && row.recipe_name !== "(deduped)" ? row.recipe_name : "YouTube recipe import";
    const meta = document.createElement("div");
    meta.className = "activity-meta";
    const user = document.createElement("span");
    user.textContent = row.user || "unknown";
    const time = document.createElement("time");
    time.dateTime = row.ts || "";
    time.textContent = row.ts ? row.ts.replace("T", " ").replace("Z", " UTC") : "";
    meta.append(user, time);
    content.append(title, meta);
    const [statusText, statusClass] = activityStatus(row.status);
    const badge = document.createElement("span");
    badge.className = `status-badge ${statusClass}`;
    badge.textContent = statusText;
    top.append(content, badge);
    card.appendChild(top);

    const links = document.createElement("div");
    links.className = "activity-links";
    const sourceUrl = safeHttpUrl(row.url, youtubeHosts);
    if (sourceUrl) {
      const link = document.createElement("a");
      link.href = sourceUrl;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = "Video ↗";
      links.appendChild(link);
    }
    if (row.recipe_id) {
      const recipeUrl = safeHttpUrl(`${tandoorBase}/recipe/${encodeURIComponent(row.recipe_id)}`);
      if (recipeUrl) {
        const link = document.createElement("a");
        link.href = recipeUrl;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = "Recipe ↗";
        links.appendChild(link);
      }
    }
    if (links.childNodes.length) card.appendChild(links);
    elements.activityList.appendChild(card);
  });
}


async function refreshDashboard() {
  elements.refreshButton.disabled = true;
  try {
    const [me, stats, recent] = await Promise.all([
      fetchJson("/api/me"),
      fetchJson("/api/stats"),
      fetchJson("/api/recent?limit=10"),
    ]);
    currentUser = me.user || "unknown";
    elements.me.textContent = currentUser;
    elements.statTotal.textContent = String(stats.total_imports ?? "—");
    elements.statToday.textContent = String(stats.imports_today ?? "—");
    elements.statUsers.textContent = String(stats.unique_users_7d ?? "—");
    elements.statSuccess.textContent = stats.success_rate_7d == null
      ? "—"
      : `${Math.round(stats.success_rate_7d * 100)}%`;
    renderActivity(recent);
  } catch {
    elements.me.textContent = "Unavailable";
  } finally {
    elements.refreshButton.disabled = false;
  }
}


elements.themeButton.addEventListener("click", cycleTheme);
elements.importForm.addEventListener("submit", startImport);
elements.reviewForm.addEventListener("submit", confirmReview);
elements.cancelButton.addEventListener("click", cancelReview);
elements.url.addEventListener("input", schedulePreview);
elements.refreshButton.addEventListener("click", refreshDashboard);
if (playlistEnabled && elements.playlistForm) {
  elements.playlistForm.addEventListener("submit", importPlaylist);
}

const savedTheme = localStorage.getItem("theme") || "auto";
applyTheme(savedTheme);
window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
  if ((localStorage.getItem("theme") || "auto") === "auto") applyTheme("auto");
});

refreshDashboard();
const restoredJob = localStorage.getItem(activeJobKey);
if (restoredJob && /^[a-f0-9]{32}$/.test(restoredJob)) {
  currentJobId = restoredJob;
  setImportBusy(true);
  setProgress({ status: "running", phase: "Resuming import status", progress: 1 });
  pollJob();
}
