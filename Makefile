PYTHON ?= python3

.PHONY: run install uninstall test test-gnome package check
run:
	$(PYTHON) -IB src/window.py
install:
	$(PYTHON) manage.py install
uninstall:
	$(PYTHON) manage.py uninstall
test:
	$(PYTHON) -B -m unittest discover -s tests -v
test-gnome: package
	./tests/gnome.sh
check: test
	node --input-type=module --check < src/extension.js
	node --input-type=module --check < tests/panel.js
	bash -n tests/gnome.sh
	ruff check manage.py src tests
	ruff format --check manage.py src tests
package:
	$(PYTHON) manage.py package
