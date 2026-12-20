"""Vercel serverless entrypoint.

Vercel's filesystem is read-only except /tmp, but several modules create
./storage, ./logs etc. at import time. Chdir to /tmp before importing the
real app so those relative paths land somewhere writable. Dashboard/static
paths in backend.main are __file__-relative, so they still resolve.
"""
import os

os.chdir("/tmp")

from backend.main import app  # noqa: E402,F401
