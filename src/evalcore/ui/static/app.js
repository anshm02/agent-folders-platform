"use strict";
// The pages work by themselves. This adds: following what is going on, sending a folder, and copying a link.

const EVERY = 2500; // milliseconds
const SKIPPED = /^(node_modules|__pycache__|venv)$/;
const MADE_BY_PROGRAMS = /^(dist|build|target)$/; // at the top of a folder; further down they can be anything
const HIDDEN_BUT_WANTED = /(^|\/)(\.claude-plugin\/plugin\.json|\.claude\/(skills|agents|commands)(\/[^/.][^/]*)+)$/;
const MOST_BYTES = 19_000_000;
const MOST_FILES = 2000;
const TOO_MANY = "This folder has more than 2,000 files. Choose only the one with your agent.";
const TOO_LARGE = "This folder is too large. Choose only the one with your agent’s skills.";

// --- following

document.addEventListener("click", (event) => {
  const summary = event.target.closest("summary");
  if (summary) summary.parentElement.dataset.touched = "yes";
});

function follow() {
  const part = document.querySelector("[data-live]");
  if (!part) return;
  setTimeout(async () => {
    try {
      if (!document.hidden && !isBusy(part)) await refresh(part);
    } catch {
      // The app was closed. It goes on when it is back.
    }
    follow();
  }, EVERY);
}

// Somebody is typing, or has typed something that isn't sent yet.
function isBusy(part) {
  const fields = [...part.querySelectorAll("input:not([type=hidden]), textarea")];
  return fields.some((one) => one === document.activeElement || one.value !== one.defaultValue);
}

async function refresh(part) {
  const answer = await fetch(location.href, { headers: { Accept: "text/html" } });
  if (!answer.ok) return;
  if (answer.redirected) return void location.assign(answer.url);
  const page = new DOMParser().parseFromString(await answer.text(), "text/html");
  const fresh = page.getElementById(part.id);
  // A test that is ready has other buttons below it, so the whole page is new.
  if (!fresh || (!("live" in fresh.dataset) && document.querySelector(".actions"))) return void location.reload();
  if (withoutKeys(fresh) === withoutKeys(part) || isBusy(part)) return;
  for (const now of part.querySelectorAll("details[data-keep]")) {
    const same = fresh.querySelector(`details[data-keep="${CSS.escape(now.dataset.keep)}"]`);
    if (!same || !now.dataset.touched) continue; // what nobody opened or closed is as the new page has it
    same.open = now.open;
    same.dataset.touched = "yes";
  }
  const before = nameOf(document.activeElement, part);
  const said = headline(part);
  part.replaceWith(document.adoptNode(fresh));
  if (before) controls(fresh).find((one) => nameOf(one, fresh) === before)?.focus({ preventScroll: true });
  document.title = page.title;
  if (headline(fresh) !== said) announce(headline(fresh));
}

function headline(part) {
  return (part.querySelector(".next h2") ?? part.querySelector("h1"))?.textContent.trim() ?? "";
}

// For people who don't see that the page has changed.
function announce(text) {
  let place = document.getElementById("announce");
  if (!place) {
    place = document.createElement("p");
    place.id = "announce";
    place.className = "unseen";
    place.setAttribute("role", "status");
    document.body.append(place);
  }
  setTimeout(() => (place.textContent = text), 100); // it is read only if it changes after it is there
}

function withoutKeys(part) {
  const copy = part.cloneNode(true);
  copy.querySelectorAll('input[name="key"]').forEach((one) => one.remove());
  copy.querySelectorAll("details").forEach((one) => {
    one.removeAttribute("open");
    one.removeAttribute("data-touched");
  });
  return copy.innerHTML;
}

function controls(part) {
  return [...part.querySelectorAll("a, button, summary")];
}

// What a control is, wherever it stands on the new page.
function nameOf(element, part) {
  if (!controls(part).includes(element)) return null;
  const group = element.matches("summary") && element.parentElement.dataset.keep;
  return group || element.getAttribute("href") || element.getAttribute("aria-label") || element.textContent.trim();
}

// --- sending a folder

const drop = document.querySelector("[data-drop]");
if (drop) {
  const files = drop.querySelector("[data-files]");
  drop.querySelector("[data-choose]").addEventListener("click", () => files.click());
  drop.querySelector("[data-sure]").addEventListener("click", () => send(lastChosen, true));
  files.addEventListener("change", () => {
    const chosen = [...files.files].map((file) => ({ file, path: file.webkitRelativePath }));
    files.value = "";
    if (chosen.length) send(chosen.filter((one) => isWanted(one.path)));
  });
  // Anywhere on the page, so that a folder that misses the box doesn't open in the browser.
  window.addEventListener("dragover", (event) => {
    event.preventDefault();
    drop.classList.add("over");
  });
  window.addEventListener("dragleave", (event) => {
    if (!event.relatedTarget) drop.classList.remove("over");
  });
  window.addEventListener("drop", async (event) => {
    event.preventDefault();
    drop.classList.remove("over");
    if (drop.dataset.sending) return;
    const entries = [...event.dataTransfer.items].map((item) => item.webkitGetAsEntry?.()).filter(Boolean);
    if (!entries.length) return;
    if (entries.length > 1 || !entries[0].isDirectory) return void complain("Drop one whole folder, not single files.");
    say("Reading your folder…");
    try {
      await send(await filesIn(entries[0]));
    } catch {
      complain("We couldn’t read this folder. Try “Choose a folder” instead.");
    }
  });
}

function isWanted(path) {
  const [root, ...parts] = path.split("/");
  if (parts.slice(0, -1).some((part) => SKIPPED.test(part))) return false;
  if (parts.length > 1 && root !== "skills" && MADE_BY_PROGRAMS.test(parts[0])) return false;
  // `.claude` itself can be the chosen folder, so the whole path counts here.
  return HIDDEN_BUT_WANTED.test(path) || !parts.some((part) => part.startsWith("."));
}

async function filesIn(directory) {
  const found = [];
  const waiting = [directory];
  while (waiting.length) {
    const reader = waiting.pop().createReader();
    for (let some; (some = await new Promise((done, failed) => reader.readEntries(done, failed))).length; ) {
      for (const entry of some) {
        const path = entry.fullPath.replace(/^\//, "");
        if (entry.isDirectory) {
          if (!SKIPPED.test(entry.name) && entry.name !== ".git") waiting.push(entry);
        } else if (isWanted(path)) {
          found.push({ path, file: await new Promise((done, failed) => entry.file(done, failed)) });
        }
      }
    }
  }
  return found;
}

let lastChosen = null;

async function send(chosen, isSure = false) {
  lastChosen = chosen;
  drop.querySelector("[data-doubt]").hidden = true;
  if (!chosen.length) return complain("This folder is empty.");
  if (chosen.length > MOST_FILES) return complain(TOO_MANY);
  if (chosen.reduce((sum, one) => sum + one.file.size, 0) > MOST_BYTES) return complain(TOO_LARGE);
  const body = new FormData();
  body.append("paths", JSON.stringify(chosen.map((one) => one.path)));
  for (const one of chosen) body.append("file", one.file);
  say("Adding your folder…");
  drop.dataset.sending = "yes";
  drop.querySelector("[data-choose]").disabled = true;
  try {
    const answer = await fetch(drop.action + (isSure ? "?sure=1" : ""), { method: "POST", body });
    if (answer.status === 413) return complain(TOO_LARGE);
    const said = await answer.json();
    if (said.go) location.assign(said.go);
    else if (said.question) ask(said.question);
    else complain(said.problem);
  } catch {
    complain("The app didn’t answer. Is it still running?");
  }
}

function say(text) {
  drop.querySelector("[data-say]").textContent = text;
  drop.querySelector("[data-problem]").hidden = true;
}

function complain(text) {
  say("Drop your folder here");
  delete drop.dataset.sending;
  drop.querySelector("[data-choose]").disabled = false;
  const problem = drop.querySelector("[data-problem]");
  problem.textContent = text;
  problem.hidden = !text;
}

function ask(question) {
  complain("");
  const doubt = drop.querySelector("[data-doubt]");
  doubt.querySelector("p").textContent = question;
  doubt.hidden = false;
}

// --- copying a link

document.querySelector("[data-copy]")?.addEventListener("click", async (event) => {
  const button = event.currentTarget;
  const link = document.querySelector("[data-link]");
  try {
    await navigator.clipboard.writeText(link.value);
    button.textContent = "Copied";
  } catch {
    link.select(); // the person copies it by hand
  }
});

// --- a form is sent once, also if somebody clicks twice

document.addEventListener("submit", (event) => {
  if (event.defaultPrevented) return;
  if (event.target.dataset.sent) return void event.preventDefault();
  event.target.dataset.sent = "yes";
});
window.addEventListener("pageshow", () => {
  document.querySelectorAll("form[data-sent]").forEach((form) => delete form.dataset.sent);
});

follow();
