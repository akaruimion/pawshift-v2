const get = (id) => document.getElementById(id);
const state = { file: null, record: null, example: null, previous: null, busy: false, viewRequest: 0 };
const cacheKey = "pawshift-presentation";
const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const statusText = {
  routine: "Consistent with the selected routine",
  unusual: "Different from the selected routine",
  observed: "Observed · comparison unavailable",
  unclear: "Limited visual evidence",
};

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function icon(name, className = "") {
  const namespace = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(namespace, "svg");
  const use = document.createElementNS(namespace, "use");
  svg.setAttribute("class", `icon ${className}`);
  svg.setAttribute("aria-hidden", "true");
  use.setAttribute("href", `#${name}`);
  svg.append(use);
  return svg;
}

async function responseData(response) {
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || "PawShift could not complete this step. Please try again.");
  return data;
}

function notify(message = "") {
  get("error").textContent = message;
  get("error").hidden = !message;
}

function showProgress(message, value) {
  get("progress").hidden = false;
  get("progress-label").textContent = message;
  get("progress-bar").value = value;
}

function nameOnPage(name) {
  get("dog-heading").textContent = name ? `${name}'s day` : "Your dog's day";
}

async function refreshProfiles(dogId) {
  const profiles = await responseData(await fetch("/api/profiles"));
  const picker = get("saved-dog");
  picker.replaceChildren(new Option("Saved profiles", ""));
  for (const dog of profiles) picker.add(new Option(dog.name, dog.id));
  picker.hidden = !profiles.length;
  if (dogId) picker.value = dogId;
}

function remember() {
  if (state.record) sessionStorage.setItem(cacheKey, JSON.stringify({ record: state.record, example: state.example }));
  else sessionStorage.removeItem(cacheKey);
}

function clearReport() {
  get("results").hidden = true;
  state.record = null;
  state.viewRequest += 1;
  remember();
}

function chooseFile(file) {
  if (state.busy) return;
  state.file = file;
  get("file-label").textContent = file?.name || "Drag and drop your dog's video here";
  if (file) clearReport();
  notify();
}

function sendVideo(file, metadata) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `/api/analyze?${metadata}`);
    xhr.responseType = "json";
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) showProgress("Opening your recording…", 2 + Math.round(5 * event.loaded / event.total));
    };
    xhr.onerror = () => reject(new Error("PawShift could not receive the video. Check that the local app is running."));
    xhr.onload = () => {
      if (xhr.status === 202) resolve(xhr.response.job);
      else reject(new Error(xhr.response?.error || "This video could not be opened. Please try another file."));
    };
    xhr.send(file);
  });
}

function exampleQuery() {
  return state.example ? `?example=${encodeURIComponent(state.example)}` : "";
}

function activeExample() {
  return get("example").checked ? get("example-time").value : null;
}

function recordUrl(record) {
  return `/api/recordings/${encodeURIComponent(record.dog_id)}/${encodeURIComponent(record.recording_id)}`;
}

function setBusy(value) {
  state.busy = value;
  for (const id of ["analyze", "browse", "dog-name", "saved-dog", "source", "camera",
    "context", "recorded-at", "zone", "example", "example-time"]) get(id).disabled = value;
}

get("analysis-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (state.busy) return;
  const file = state.file;
  if (!file) {
    notify("Choose a video to get started.");
    get("browse").focus();
    return;
  }
  const name = get("dog-name").value.trim();
  const dogId = get("saved-dog").value;
  if (!name && !dogId) {
    notify("Enter your dog's name or choose a saved profile.");
    get("dog-name").focus();
    return;
  }
  if (get("example").checked && !activeExample()) {
    notify("Choose a start time for the example routine.");
    return;
  }
  const metadata = new URLSearchParams({
    file: file.name, name, dog: dogId, source: get("source").value, camera: get("camera").value,
    context: get("context").value, recorded_at: get("recorded-at").value, zone: get("zone").value,
  });
  state.example = activeExample();
  notify();
  setBusy(true);
  state.viewRequest += 1;
  get("results").hidden = true;
  showProgress("Opening your recording…", 2);
  try {
    const jobId = await sendVideo(file, metadata);
    let current;
    do {
      await pause(350);
      current = await responseData(await fetch(`/api/jobs/${jobId}`));
      if (current.state === "working") showProgress(current.message, current.progress);
    } while (current.state === "working");
    if (current.state === "failed") throw new Error(current.message);
    state.record = { dog_id: current.dog_id, recording_id: current.recording_id, fresh: current.fresh };
    await loadReport();
    await refreshProfiles(current.dog_id);
  } catch (error) {
    notify(error.message);
  } finally {
    setBusy(false);
    get("progress").hidden = true;
  }
});

function finding(item) {
  const card = element("article", item.image ? "finding has-image" : "finding");
  if (item.image) {
    const image = element("img", "evidence");
    image.src = item.image;
    image.alt = "Sampled frames from the uploaded recording";
    image.loading = "eager";
    card.append(image);
  }
  const main = element("div", "finding-main");
  main.append(element("time", "", `${item.time} · Unusual activity`),
    element("h3", "", item.title), element("p", "", item.description), element("p", "why", item.why));
  const aside = element("div", "finding-aside");
  for (const [glyph, color, label, detail] of [
    ["why", "purple", "Possible explanation", item.hypothesis],
    ["target", "routine", "Suggested action", item.action],
  ]) {
    const row = element("div");
    const copy = element("div");
    copy.append(element("strong", "", label), element("p", "", detail));
    row.append(icon(glyph, color), copy);
    aside.append(row);
  }
  card.append(main, aside);
  return card;
}

function timelineRow(item) {
  const row = element("li", item.status);
  const contents = element("div");
  contents.append(element("strong", "", item.title));
  for (const detail of item.details.slice(0, 3)) contents.append(element("p", "", detail));
  if (item.location) contents.append(element("p", "secondary", item.location));
  if (item.objects.length) contents.append(element("p", "secondary", `In view · ${item.objects.join(", ")}`));
  contents.append(element("small", "", statusText[item.status]));
  row.append(element("span", "dot"), element("time", "", item.time), contents);
  return row;
}

async function loadReport() {
  if (!state.record) return;
  const request = ++state.viewRequest;
  const url = recordUrl(state.record);
  const query = exampleQuery();
  const result = await responseData(await fetch(url + query));
  if (request !== state.viewRequest) return;
  state.previous = null;
  get("answers").replaceChildren();
  nameOnPage(result.dog);
  get("dog-name").value = result.dog;
  get("result-file").textContent = result.file;
  get("coverage").textContent = result.coverage;
  get("reuse-note").hidden = state.record.fresh !== false;
  get("example-banner").hidden = !result.example;
  get("example-banner").textContent = result.example
    ? `Example routine · The video observations are real. The prior days are fictional. ${result.example} is the comparison start time.`
    : "";
  for (const key of ["observed", "routine", "unusual"]) get(key).textContent = result[key] ?? "—";
  const alertList = get("attention-body");
  alertList.replaceChildren(...result.alerts.map(finding));
  if (!result.alerts.length) {
    const message = result.unusual === null
      ? (result.example ? "The example routine could not classify these observed activities."
        : "PawShift is still learning this dog's routine. " + result.reason)
      : "No unusual events were found among the observations that could be compared.";
    alertList.append(element("p", result.unusual === null ? "attention-empty" : "attention-empty ready", message));
  }
  get("timeline").replaceChildren(...result.timeline.map(timelineRow));
  get("empty-timeline").hidden = result.timeline.length !== 0;
  get("journal-title").textContent = result.journal_title;
  get("journal").textContent = result.summary;
  get("recommendations").replaceChildren(...result.recommendations.map((text) => {
    const li = element("li");
    li.append(icon("check"), element("span", "", text));
    return li;
  }));
  get("download").href = url + "/report" + query;
  get("results").hidden = false;
  remember();
}

get("browse").addEventListener("click", () => get("clip").click());
get("clip").addEventListener("change", () => chooseFile(get("clip").files[0]));
const dropzone = get("dropzone");
dropzone.addEventListener("dragover", (event) => {
  event.preventDefault();
  if (!state.busy) dropzone.classList.add("dragover");
});
dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
dropzone.addEventListener("drop", (event) => {
  event.preventDefault();
  dropzone.classList.remove("dragover");
  chooseFile(event.dataTransfer.files[0]);
});
get("saved-dog").addEventListener("change", (event) => {
  const chosen = event.target.selectedOptions[0];
  if (chosen.value !== state.record?.dog_id) clearReport();
  get("dog-name").value = chosen.value ? chosen.text : "";
  nameOnPage(get("dog-name").value);
});
get("dog-name").addEventListener("input", (event) => {
  clearReport();
  get("saved-dog").value = "";
  nameOnPage(event.target.value.trim());
});
for (const id of ["example", "example-time"]) {
  get(id).addEventListener("change", async () => {
    get("example-clock").hidden = !get("example").checked;
    if (!state.record || state.busy || (get("example").checked && !activeExample())) return;
    state.example = activeExample();
    try {
      await loadReport();
    } catch (error) {
      notify(error.message);
    }
  });
}

get("ask-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const question = get("question").value.trim();
  if (!question || !state.record || state.busy) return;
  const current = state.viewRequest;
  const button = get("ask-button");
  button.disabled = true;
  get("question").value = "";
  const answers = get("answers");
  answers.append(element("p", "asked", question));
  try {
    const response = await fetch(recordUrl(state.record) + "/ask", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question, previous: state.previous, example: state.example }),
    });
    const answer = await responseData(response);
    if (current !== state.viewRequest) return;
    state.previous = answer;
    const bubble = element("div", "answer", answer.answer);
    if (answer.citations.length) {
      const times = answer.citations.map((item) => item.offset);
      bubble.append(element("small", "", `Sampled at ${[...new Set(times)].join(", ")}`));
    }
    answers.append(bubble);
  } catch (error) {
    if (current === state.viewRequest) answers.append(element("p", "answer", error.message));
  } finally {
    button.disabled = false;
    get("question").focus();
  }
});

async function restore() {
  let saved;
  try {
    saved = JSON.parse(sessionStorage.getItem(cacheKey));
    if (saved?.record) {
      state.record = saved.record;
      state.example = saved.example;
      get("example").checked = Boolean(state.example);
      get("example-clock").hidden = !state.example;
      if (state.example) get("example-time").value = state.example;
      await loadReport();
    }
    await refreshProfiles(state.record?.dog_id);
  } catch {
    if (saved?.record) {
      state.record = null;
      remember();
    }
  }
}
const smallScreen = window.matchMedia("(max-width: 530px)");
function setQuestionPrompt() {
  get("question").placeholder = smallScreen.matches ? "Ask about your dog's day" : "What should I pay attention to tomorrow?";
}
smallScreen.addEventListener("change", setQuestionPrompt);
setQuestionPrompt();
restore();
