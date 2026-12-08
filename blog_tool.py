#!/usr/bin/env python3
"""Entrypoint for the Sakamichi Blog Image Grabber & Monitor (PC + iOS Web & CLI)."""
from __future__ import annotations

import sys

from sakamichi_blog.cli import main

if __name__ == "__main__":
    sys.exit(main())
