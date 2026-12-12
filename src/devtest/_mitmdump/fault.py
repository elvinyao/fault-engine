"""devtest fault injection for standard mitmdump.

mitmdump -s fault.py --set devtest_profile=/data/profiles/<name>.yaml
"""

from devtest.addon import DevtestAddon

addons = [DevtestAddon()]
