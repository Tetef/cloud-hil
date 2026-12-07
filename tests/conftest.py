"""The suite checks the default public name; tests/test_canonical.py sets another one itself."""
from cloudhil import siteconf

siteconf.set_site(siteconf.DEFAULT, [siteconf.DEFAULT])
