// Opens steps, and keeps the progress of a batch up to date. Every page also works without this.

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
  const details = step && step.querySelector("details");
  if (!details) return;
  details.open = true;
  step.scrollIntoView();
}

async function refreshProgress() {
  if (document.hidden) return;
  const answer = await fetch(location.href).catch(() => null);
  if (!answer || !answer.ok) return;
  const page = new DOMParser().parseFromString(await answer.text(), "text/html");
  const shown = [...document.querySelectorAll(".progress")];
  const fresh = [...page.querySelectorAll(".progress")];
  if (shown.length !== fresh.length) {
    location.reload(); // a batch has ended, so there are new results
    return;
  }
  shown.forEach((section, place) => section.replaceWith(fresh[place]));
}

addOpenAll();
openLinkedStep();
window.addEventListener("hashchange", openLinkedStep);
if (document.querySelector(".progress")) setInterval(refreshProgress, REFRESH_MS);
