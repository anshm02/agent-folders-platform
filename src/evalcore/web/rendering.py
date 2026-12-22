"""The templates. They escape everything; only `markdown.to_html` makes markup that they take over."""

from pathlib import Path

from fastapi.responses import HTMLResponse
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from evalcore.web import addresses, content, markdown, posting, run_view, words

STATIC = Path(__file__).parent / "static"

_templates = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "templates"),
    autoescape=True,
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)
_templates.globals |= {
    "to": addresses,
    "count": words.count,
    "RESULTS": words.RESULTS,
    "around": run_view.around,
    "step_of": run_view.step_of,
    "new_key": posting.new_key,
    "RULES": words.RULES,
}
_templates.filters |= {
    "when": words.when,
    "clock": words.clock,
    "cost": words.cost,
    "duration": words.duration,
    "minutes": words.minutes,
    "per_run": words.per_run,
    "percent": words.percent,
    "model": words.model,
    "tool_names": words.tool_names,
    "result_of": words.result_of,
    "tries": words.tries,
    "compared": words.compared,
    "listed": words.listed,
    "as_yaml": content.as_yaml,
    "as_markdown": markdown.to_html,
    "by_stage": run_view.by_stage,
}


def page(template: str, *, status: int = 200, headers: dict | None = None, **values) -> HTMLResponse:
    html = _templates.get_template(template).render(values)
    return HTMLResponse(html.encode(errors="replace"), status, headers)  # a log can hold half an emoji
