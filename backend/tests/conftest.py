"""Test-wide defaults: no real provider is configured or contacted unless a test opts in.

``AI_ENABLED`` defaults to ``false`` here (an explicit OS variable still wins), so the suite
runs in a clean checkout without ``backend/.env`` and never uses provider keys from it.
"""
import os

os.environ.setdefault("AI_ENABLED", "false")
