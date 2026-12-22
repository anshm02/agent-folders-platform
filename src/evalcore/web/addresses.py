"""The address of every page. Templates use these by name."""

from urllib.parse import quote, urlencode


def _address(*parts: str, **query) -> str:
    chosen = {name: value for name, value in query.items() if value is not None}
    path = "/" + "/".join(quote(part) for part in parts)
    return path + (f"?{urlencode(chosen)}" if chosen else "")


def folder(folder_id: str, page: str = "") -> str:
    return _address("folders", folder_id, *([page] if page else []))


def files(folder_id: str, version: int | None = None) -> str:
    return _address("folders", folder_id, "files", version=version)


def file(folder_id: str, name: str, version: int | None = None) -> str:
    return _address("folders", folder_id, "files", name, version=version)


def tests(folder_id: str, version: int | None = None) -> str:
    return _address("folders", folder_id, "tests", version=version)


def test(
    folder_id: str, slug: str, model: str | None = None, version: int | None = None, number: int | None = None
) -> str:
    """`number` is that of the try, from 1."""
    return _address("folders", folder_id, "tests", slug, model=model, version=version, **{"try": number})


def runs(folder_id: str, show: str = "all", page: int | None = None) -> str:
    return _address("folders", folder_id, "runs", page=page, show=show)


def compare(folder_id: str, base: int, new: int, model: str | None = None) -> str:
    return _address("folders", folder_id, "compare", base=base, new=new, model=model)


def run(run_id: str) -> str:
    return _address("runs", run_id)


def run_log(run_id: str) -> str:
    return _address("runs", run_id, "log")


def run_file(run_id: str, name: str) -> str:
    return _address("runs", run_id, "files", name)
