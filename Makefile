# verduflix — one documented command for the test suite.
#
# The tests import the tool modules by bare name (`import framextv_dl`), so the
# discovery root must be `tools/`; running `unittest discover` from the project
# root raises `ModuleNotFoundError: framextv_dl`. `-s ../tests -t ../tests`
# keeps the test package intact while `discover` finds the modules.

.PHONY: test

test:
	cd tools && python3 -m unittest discover -s ../tests -t ../tests
