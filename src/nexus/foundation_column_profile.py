"""Profile declared column types before admitting a physical binding."""

from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
import re

from .foundation_values import decimal_cell
from .ontology_normalization import normalize_date
from .relationships import normalized_name


_DATE_SHAPE = re.compile(r'\d{4}(?:\D\d{1,2}){0,2}\Z|\d{1,2}[./-]\d{1,2}[./-]\d{4}\Z|[A-Za-z]{3,9} \d{1,2},? \d{4}\Z|\d{1,2} [A-Za-z]{3,9} \d{4}\Z')


@lru_cache(maxsize=8192)
def parse_declared_date(text):
    return normalize_date(text) if _DATE_SHAPE.fullmatch(text) else None


@dataclass(frozen=True, slots=True)
class ColumnProfile:
    values: Counter
    numeric: Counter
    dates: Counter
    letters: int

    @classmethod
    def from_values(cls, values):
        counts = Counter(str(value).strip() for value in values if value is not None and str(value).strip())
        numeric, dates = Counter(), Counter()
        letters = 0
        for token, count in counts.items():
            if (number := decimal_cell(token)) is not None:
                numeric[number] += count
            if parsed := parse_declared_date(token):
                dates[parsed] += count
            if any(char.isalpha() for char in token):
                letters += count
        return cls(counts, numeric, dates, letters)

    @property
    def observed(self):
        return sum(self.values.values())

    def share(self, numerator):
        return numerator / max(1, self.observed)

    def date_fraction(self, start, end):
        return self.share(sum(count for date, count in self.dates.items() if start[:len(date)] <= date <= end[:len(date)]))

    def numeric_range(self, low, high, *, integer=False):
        lower, upper = Decimal(str(low)), Decimal(str(high))
        return self.share(sum(count for number, count in self.numeric.items() if lower <= number <= upper
                              and (not integer or number == number.to_integral_value())))

    def vocabulary_fraction(self, normalized_aliases):
        return self.share(sum(count for name, count in self.values.items() if normalized_name(name) in normalized_aliases))
