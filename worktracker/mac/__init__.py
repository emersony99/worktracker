"""macOS sensor adapters (pyobjc / Quartz / osascript).

Every module here MUST be importable on non-macOS for testing: defer or guard
the framework import so `import worktracker.mac.foo` never raises on Linux, and
have functions degrade gracefully (return None / 0.0) when the framework is
absent. Unit tests inject fakes via the fixtures in tests/conftest.py.
"""
