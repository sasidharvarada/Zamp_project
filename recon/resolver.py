"""Who is this? Map free-text names (bank descriptions, email signatures) to customers.

Bank descriptions truncate and squash names ('BRIGHTPATHENGI', 'ZENITH LOGISTICS PRI',
'ORIONHOSP'), so matching is prefix-based on compacted names, using a sorted key list and
bisect: O(log n) per lookup, not a scan over all customers.
"""

from __future__ import annotations

import bisect
import re
from collections import defaultdict

from .models import Customer
from .text import compact, core_name

MIN_FRAGMENT = 5  # shorter fragments ('OPAL', 'JUPI') are too ambiguous on their own

_TRADES_AS = re.compile(
    r"(?:trades|trading|doing business|d/b/a|brand(?:ed)?)\s+(?:as|name)?\s*['\"“‘]([^'\"”’]{3,60})['\"”’]",
    re.IGNORECASE,
)
_UNIT_OF = re.compile(
    r"^\s*(?P<alias>[A-Za-z0-9&.' ]{3,60}?)\s*\((?:a\s+)?(?:unit|division|brand|subsidiary|part)\s+of\s+"
    r"(?P<parent>[^)]+)\)",
    re.IGNORECASE | re.MULTILINE,
)


def trading_names_from_notes(notes: str) -> tuple[str, ...]:
    return tuple(m.group(1).strip() for m in _TRADES_AS.finditer(notes or ""))


class CustomerResolver:
    def __init__(self, customers: dict[str, Customer]):
        self._customers = customers
        self._owners: dict[str, set[str]] = defaultdict(set)
        self._sorted_keys: list[str] | None = None
        for c in customers.values():
            for name in (c.legal_name, *c.aliases, *c.trading_names):
                self.learn(name, c.id)

    def learn(self, name: str, customer_id: str) -> None:
        """Register another name for a customer (alias, trading name, 'a unit of' ...)."""
        for key in {compact(name), core_name(name)}:
            if len(key) >= MIN_FRAGMENT:
                self._owners[key].add(customer_id)
        self._sorted_keys = None

    @property
    def _keys(self) -> list[str]:
        if self._sorted_keys is None:
            self._sorted_keys = sorted(self._owners)
        return self._sorted_keys

    def resolve(self, fragment: str) -> frozenset[str]:
        """Customers whose name starts with `fragment`, or whose name `fragment` starts with.

        Returns the customers behind the longest such match; several ids mean ambiguous.
        """
        s = compact(fragment)
        if len(s) < MIN_FRAGMENT:
            return frozenset()
        # 1) fragment is a (possibly truncated) prefix of known names
        keys = self._keys
        hits: set[str] = set()
        i = bisect.bisect_left(keys, s)
        while i < len(keys) and keys[i].startswith(s):
            hits |= self._owners[keys[i]]
            i += 1
        if hits:
            return frozenset(hits)
        # 2) a known name is a prefix of the fragment ('ACME FOODS PVT LTD MUMBAI')
        for n in range(len(s), MIN_FRAGMENT - 1, -1):
            owners = self._owners.get(s[:n])
            if owners:
                return frozenset(owners)
        return frozenset()

    def resolve_in_text(self, text: str) -> frozenset[str]:
        """Find a customer named anywhere in a block of text (e.g. an email signature).

        Lines are scanned bottom-up because signatures sit at the end; the first line that
        names exactly one customer wins.
        """
        for line in reversed([ln.strip() for ln in text.splitlines() if ln.strip()]):
            m = _UNIT_OF.match(line)
            if m:
                parents = self.resolve(m.group("parent"))
                if len(parents) == 1:
                    self.learn(m.group("alias"), next(iter(parents)))
                    return parents
            hit = self.resolve(line)
            if len(hit) == 1 and len(compact(line)) <= 60:
                return hit
        return frozenset()

    def name(self, customer_id: str) -> str:
        return self._customers[customer_id].legal_name
