"""Isolated multi-tenant user-product backend.

Nothing in this package reads the personal-agent SQLite store, Sheets cache,
local CV directories, or owner-provided environment credentials.  It is the
only permitted persistence seam for the ``feat/users`` product.
"""
