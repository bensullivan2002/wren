"""The day's exchange rate from US dollars to pounds, for the footer's costs.

Providers price in dollars. The first time the app opens each day, Wren asks
Frankfurter, a free service that republishes the European Central Bank's
reference rates, for the day's rate, and saves it in:

    ~/.wren/exchange-rate.json

Every later run that day uses the saved rate without asking. If the lookup
fails, the last saved rate is used, however old. If there has never been
one, costs are shown in dollars, as the providers price them.

The bank publishes on working days only, so on a Saturday the newest rate is
Friday's: `rate_date` says which day the rate is for, and `looked_up_on`
says when Wren asked. The cache is good until `looked_up_on` isn't today.

The request carries nothing about you, your code or your conversation: it's
a fixed URL. It's the one network call Wren makes that isn't to the model.
"""

from __future__ import annotations

import json
import os
import tempfile
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

RATE_URL = "https://api.frankfurter.dev/v1/latest?base=USD&symbols=GBP"
SOURCE = "European Central Bank reference rate, via frankfurter.dev"
TIMEOUT = 5
CACHE_FILE = Path(".wren") / "exchange-rate.json"

LOOKUP_FAILED = (OSError, ValueError, KeyError, TypeError, ArithmeticError)


@dataclass(frozen=True)
class Rate:
    gbp_per_usd: Decimal
    rate_date: str
    looked_up_on: str


def fetch_rate() -> tuple[Decimal, str]:
    request = urllib.request.Request(RATE_URL, headers={"User-Agent": "wren"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310 - a fixed https URL
        data = json.load(response)
    # D160: str() first, so a float's binary error isn't carried into the Decimal.
    return Decimal(str(data["rates"]["GBP"])), str(data["date"])


class ExchangeRate:
    def __init__(
        self,
        home: Path | None = None,
        fetch: Callable[[], tuple[Decimal, str]] = fetch_rate,
        today: Callable[[], str] = lambda: date.today().isoformat(),
    ) -> None:
        self.path = (home if home is not None else Path.home()) / CACHE_FILE
        self.fetch = fetch
        self.today = today
        self.rate: Rate | None = self._load()
        self._tried_on: str | None = None

    @property
    def gbp_per_usd(self) -> Decimal | None:
        return self.rate.gbp_per_usd if self.rate else None

    def claim_lookup(self) -> bool:
        today = self.today()
        if (self.rate and self.rate.looked_up_on == today) or self._tried_on == today:
            return False
        self._tried_on = today
        return True

    def look_up(self) -> Rate | None:
        try:
            gbp_per_usd, rate_date = self.fetch()
            if not 0 < gbp_per_usd < 10:
                raise ValueError(f"not a plausible rate: {gbp_per_usd}")
        except LOOKUP_FAILED:
            return self.rate
        self.rate = Rate(gbp_per_usd, rate_date, self.today())
        try:
            self._save()
        except OSError:
            pass
        return self.rate

    def _load(self) -> Rate | None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            rate = Rate(
                Decimal(data["gbp_per_usd"]),
                str(data["rate_date"]),
                str(data["looked_up_on"]),
            )
        except (
            *LOOKUP_FAILED,
            AttributeError,
        ):
            return None
        return rate if 0 < rate.gbp_per_usd < 10 else None

    def _save(self) -> None:
        assert self.rate is not None  # noqa: S101 - only called once a rate is set
        data = {
            "gbp_per_usd": str(self.rate.gbp_per_usd),
            "rate_date": self.rate.rate_date,
            "looked_up_on": self.rate.looked_up_on,
            "source": SOURCE,
            "url": RATE_URL,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=self.path.parent, prefix=".exchange-rate-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            os.replace(temporary, self.path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
