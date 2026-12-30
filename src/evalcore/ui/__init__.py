"""The app that people use: connect a folder, generate tests, review them, run them. `evalcore serve` opens it.

It is for somebody who knows the work and not the technology: one page per folder, one test per screen, one next step.
What a folder needs next is decided in `standing.py`, never in here. The technical pages (every step of a run, the AI
grader, comparing versions) are in `web/`; `evalcore serve --workbench` opens those.

- `app.py`: the app and its error pages
- `pages/`: what each address answers
- `addresses.py`: the address of every page
- `wording.py`: the words for states, steps and buttons
- `papers.py`: documents as they would look on paper, with a highlighter
- `story.py`: what the agent did, in a few plain steps
- `uploads.py`: a folder that was dropped into the browser
"""

from evalcore.ui.app import create_app

__all__ = ["create_app"]
