"""The test suite runs as a development machine: PV_ENV=development unless the shell says
otherwise (app/config.py refuses the built-in defaults when PV_ENV is unset). Tests that check
the refusal set or remove PV_ENV themselves."""

import os

os.environ.setdefault("PV_ENV", "development")
