"""The web pages. `create_app` makes the app; `evalcore serve` runs it.

Pages only read and show: every number comes from `results.py`. Each of these has one place:

- `security.py`: who may ask, and the headers of every answer
- `addresses.py`: the address of every page
- `lookup.py`: what an address names, or a 404
- `markdown.py`: Markdown to safe HTML
- `content.py`: how a file, or the difference of two, is shown
- `words.py`: times, costs, counts and results in words
- `run_view.py`: one run in detail, for a test's page and a run's page
- `rendering.py`: the templates, which escape everything
"""

from evalcore.web.app import create_app

__all__ = ["create_app"]
