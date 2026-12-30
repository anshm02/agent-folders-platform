"""Who sits at this computer, for "Approved by". There are no accounts: the app runs on one computer."""

import getpass
import os
import pwd


def of_this_computer() -> str:
    """The person's full name, or else the name of their account."""
    try:
        full = pwd.getpwuid(os.getuid()).pw_gecos.partition(",")[0].strip()
    except KeyError:
        full = ""
    return full or getpass.getuser()
