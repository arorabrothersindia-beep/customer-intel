"""Access logs without query strings (audit M1).

Customers search finds a customer by an email or a mobile number typed into `?q=`; the vault
keeps those encrypted (D91), so the request line in the access log must not keep them in plain
text. The path is enough to read traffic and errors; the query string is never logged.
"""

import logging


class DropQueryStrings(logging.Filter):
    """Cut the query string from uvicorn's access line: (client, method, path, version, status)."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) == 5 and isinstance(args[2], str):
            record.args = (args[0], args[1], args[2].split("?", 1)[0], args[3], args[4])
        return True


def install() -> None:
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, DropQueryStrings) for f in access.filters):
        access.addFilter(DropQueryStrings())
