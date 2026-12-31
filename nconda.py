# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""Monkeypatch niquests to benchmark difference."""

import logging
import sys
from sys import modules

import niquests
import requests  # noqa: TID253
from niquests.packages import urllib3

logging.getLogger("urllib3").setLevel(logging.DEBUG)
logging.getLogger("urllib3_future").setLevel(logging.DEBUG)

modules["requests"] = niquests
modules["requests.adapters"] = niquests.adapters
modules["requests.exceptions"] = niquests.exceptions
modules["requests.compat"] = requests.compat
modules["requests.packages.urllib3"] = urllib3

from conda.cli import main

sys.exit(main())
