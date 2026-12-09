#!/usr/bin/env python3
"""Starts the TeamSleuth graphical interface."""

import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()
    from teamsleuth.gui.main import gui

    sys.exit(gui())
