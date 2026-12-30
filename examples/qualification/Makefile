# The runner is optional. Only the native commands are part of Spex itself.
PYTHON ?= python3
GO ?= go
ARCH ?= $(shell $(GO) env GOARCH)
OUT ?= work/planned
.PHONY: build plan test images
build:
	mkdir -p bin
	$(GO) build -o bin/spex ../../cmd/spex
	$(GO) build -o bin/spex-probe ../../cmd/spex-probe
	$(GO) build -o bin/spex-demo-stack ../../cmd/spex-demo-stack
	$(GO) build -o bin/echo ./cmd/echo
	$(GO) build -o bin/telemetry-seed ./cmd/telemetry-seed

plan: build
	$(PYTHON) -B fixture/launch.py --plan-only --out "$(OUT)"

test: build
	$(PYTHON) -B -m unittest discover -s tests

images:
	mkdir -p work
	$(PYTHON) -B fixture/images.py --arch "$(ARCH)" --out work/probes.tar --ids work/images.json
