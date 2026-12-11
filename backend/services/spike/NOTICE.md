# Third-party code in this folder

`jpatch.py` and `jdiff.py` are vendored, unmodified copies from
**jojodiff-python** by superhac — a Python port of the JojoDiff binary
diff/patch utilities:

- Source: https://github.com/superhac/jojodiff-python
- The patch format is compatible with the original C++ JojoDiff
  (http://jojodiff.sourceforge.net/).
- The upstream repository carries no separate LICENSE file; the files are
  reproduced here with attribution for use by the Spike 2 Patch tool.
  `jpatch.py` is used at runtime to apply user-supplied DIF files;
  `jdiff.py` is included for the test suite's round-trip tests only —
  the manager does not create DIF files.

No Stern or game code, SD card images, or DIF files are included in this
folder or anywhere in this project. DIF files are supplied by the user.
