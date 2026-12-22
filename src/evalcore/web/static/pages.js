// Opens steps, keeps progress and estimates up to date, and adds rows to a form. Every page also works without this.

const REFRESH_MS = 4000;

function addOpenAll() {
  const happened = document.querySelector(".happened");
  const steps = happened ? [...happened.querySelectorAll(".steps details")] : [];
  if (steps.length < 2) return;
  const button = document.createElement("button");
  const name = () => { button.textContent = steps.every((step) => step.open) ? "Close all steps" : "Open all steps"; };
  button.type = "button";
  button.addEventListener("click", () => {
    const open = !steps.every((step) => step.open);
    steps.forEach((step) => { step.open = open; });
    name();
  });
  name();
  happened.querySelector("h2").after(button);
}

// A piece of evidence links to the step that it is from.
function openLinkedStep() {
  const step = document.getElementById(location.hash.slice(1));
  const details = step && step.matches(".steps > li") && step.querySelector("details");
  if (!details) return;
  details.open = true;
  step.scrollIntoView();
}

// What goes on in the background: test runs, drafting, grading. When something has ended, the rest of the page has
// changed too, so it is loaded again, unless somebody is filling in a form.
let isTyping = false;
document.addEventListener("input", () => { isTyping = true; });

async function refreshLive() {
  if (document.hidden) return;
  const answer = await fetch(location.href).catch(() => null);
  if (!answer || !answer.ok) return;
  const page = new DOMParser().parseFromString(await answer.text(), "text/html");
  for (const section of document.querySelectorAll("[data-live]")) {
    const fresh = page.getElementById(section.id);
    const hasEnded = !fresh || !("live" in fresh.dataset);
    if (hasEnded && !isTyping) {
      location.reload();
      return;
    }
    if (fresh) section.replaceWith(fresh);
  }
}

function addLiveEstimate() {
  const form = document.querySelector("[data-test=run-form]");
  if (!form) return;
  form.querySelector("[data-test=update-estimate]").hidden = true;
  let last = 0;
  form.addEventListener("input", async () => {
    const mine = ++last;
    const answer = await fetch(`${form.action}?${new URLSearchParams(new FormData(form))}`).catch(() => null);
    if (!answer || !answer.ok || mine !== last) return; // a later change has asked again
    const page = new DOMParser().parseFromString(await answer.text(), "text/html");
    const fresh = page.getElementById("estimate");
    if (mine === last) document.getElementById("estimate").replaceWith(fresh);
  });
}

// One more file or check, without losing the place on the page.
function addRowsInPlace() {
  document.addEventListener("submit", async (event) => {
    const form = event.target, button = event.submitter;
    if (!form.matches(".test-form") || !button || button.name !== "add") return;
    event.preventDefault();
    const count = form.querySelectorAll(".row").length;
    const body = new URLSearchParams(new FormData(form, button));
    form.inert = true; // or what is typed meanwhile would be lost
    const answer = await fetch(form.action, { method: "POST", body }).catch(() => null);
    form.inert = false;
    if (!answer || !answer.ok) {
      const said = document.createElement("p");
      said.className = "problem";
      said.textContent = "This didn't work. Is evalcore still running?";
      button.after(said);
      return;
    }
    const page = new DOMParser().parseFromString(await answer.text(), "text/html");
    const fresh = page.querySelector(".test-form");
    form.replaceWith(fresh);
    showExamples();
    const rows = [...fresh.querySelectorAll(button.value === "file" ? ".row:not(.check)" : ".row.check")];
    if (fresh.querySelectorAll(".row").length > count) rows.at(-1).querySelector("input:not([type=hidden])").focus();
  });
}

// Beside the settings of a rule, what this type of rule needs.
function showExamples() {
  for (const row of document.querySelectorAll(".check")) {
    const type = row.querySelector("select[name$=-type]"), settings = row.querySelector("textarea[name$=-settings]");
    const show = () => {
      const example = document.querySelector(`[data-example="${type.value}"]`);
      settings.placeholder = example ? example.textContent.trim() : "";
    };
    type.addEventListener("change", show);
    show();
  }
}

addOpenAll();
openLinkedStep();
addLiveEstimate();
addRowsInPlace();
showExamples();
window.addEventListener("hashchange", openLinkedStep);
if (document.querySelector("[data-live]")) setInterval(refreshLive, REFRESH_MS);
