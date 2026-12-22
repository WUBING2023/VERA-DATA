"""One local syntax repair. Change quoting on relation aliases only, never literals."""
from ..algorithms.inquiry_sql import quote_aliases

__all__ = ["quote_aliases"]
