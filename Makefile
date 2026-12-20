FLAVOR ?= standard
PYTHON ?= python3

.PHONY: test build run dmg release
test:
	$(PYTHON) -m unittest discover -s tests -v
build:
	bash packaging/build.sh "$(FLAVOR)"
run: build
	open -g "dist/$(FLAVOR)/ParaShoot.app"
dmg:
	bash packaging/dmg.sh "$(FLAVOR)" development
release:
	bash packaging/dmg.sh "$(FLAVOR)" release
