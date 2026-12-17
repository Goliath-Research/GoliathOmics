#!/usr/bin/env python3
"""CLI wrapper for scrubbing legacy plaintext Patient restricted fields from history tables."""

from __future__ import annotations

import sys

from goliath_omics.security.history_scrub import main

if __name__ == "__main__":
    sys.exit(main())
