"""Constants for the FortisBC integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "fortisbc"
NAME: Final = "FortisBC"

CONF_ACCOUNT: Final = "account"

#: The portal's data changes about once a month; check twice a day.
UPDATE_INTERVAL: Final = timedelta(hours=12)
#: Bill history, usage history and new bill PDFs are fetched when the summary changes,
#: and at least this often (a bill can be corrected without the summary changing).
DETAILS_MAX_AGE: Final = timedelta(days=7)
#: How far back usage and bill history are requested (the portal offers up to 24 months).
HISTORY_MONTHS: Final = 24

STORAGE_VERSION: Final = 1

CURRENCY: Final = "CAD"
