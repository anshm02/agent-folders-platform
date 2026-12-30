"""The address of every page. Templates use these by name."""

from evalcore.web.addresses import address

HOME, CONNECT, PERSON = "/", "/connect", "/you"


def folder(folder_id: str, *page: str, **query) -> str:
    return address("folders", folder_id, *page, **query)


def test(folder_id: str, slug: str, *page: str, **query) -> str:
    return address("folders", folder_id, "tests", slug, *page, **query)


test.__test__ = False  # pytest would take it for a test


def skill(folder_id: str, path: str, **query) -> str:
    return address("folders", folder_id, "skills", path, **query)


def file(folder_id: str, path: str, **query) -> str:
    return address("folders", folder_id, "files", path, **query)


def request(token: str, *page: str, **query) -> str:
    return address("r", token, *page, **query)
