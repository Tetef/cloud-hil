"""The suite checks the default public name; tests/test_canonical.py sets another one itself."""
import os

# A flash waits for the bench host to come back; the suite must not (tests/test_pi_patience.py sets its own).
os.environ.setdefault("CLOUDHIL_PI_PATIENCE", "0")

from cloudhil import siteconf  # noqa: E402

siteconf.set_site(siteconf.DEFAULT, [siteconf.DEFAULT])
