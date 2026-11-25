"""Preliminary rules for the property review form."""


def rule(basis, **values):
    return {"basis": basis, "as_of": "2026-11", "verified": False, **values}
