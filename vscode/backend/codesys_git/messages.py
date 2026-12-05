# -*- coding: utf-8 -*-
"""Select presentation strings in an isolated worker; standalone tools keep their original language."""
from __future__ import unicode_literals

from contextlib import contextmanager
from threading import local

_context = local()


@contextmanager
def language(locale):
    previous = getattr(_context, "locale", None)
    _context.locale = locale
    try:
        yield
    finally:
        _context.locale = previous


def message(english, russian):
    return russian if (getattr(_context, "locale", None) or "ru").lower().split("-")[0] == "ru" else english


def english_message(english, russian):
    """Keep English diagnostics in standalone tools using their original locale."""
    return russian if (getattr(_context, "locale", None) or "en").lower().split("-")[0] == "ru" else english

