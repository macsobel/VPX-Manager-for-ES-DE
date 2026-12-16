"""Patch and convert Visual Pinball X tables to run on the VPMU plugin."""
import os
import sys

__version__ = "0.2.11"

# olefile walks a compound file's directory recursively; big tables hold thousands of streams.
sys.setrecursionlimit(20000)

# The upstream modules import each other by bare name.
sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "upstream"))
