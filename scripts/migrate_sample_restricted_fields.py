#!/usr/bin/env python3
"""CLI wrapper for migrating plaintext portal.Samples restricted fields to GoliathApp G1 ciphertext."""

from __future__ import annotations

import sys

from goliath_omics.security.sample_restricted import main

if __name__ == "__main__":
    sys.exit(main())
