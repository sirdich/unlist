IMAGE ?= unlist:0.1.1
REGISTRY_IMAGE ?= ghcr.io/sirdich/unlist
VERSION ?= 0.1.1

.PHONY: test build run push

test:
	.venv/bin/python -m pytest -q

build:
	docker build -t $(IMAGE) .

run: build
	docker run --rm -p 127.0.0.1:8787:8787 -v unlist-data:/data $(IMAGE)

# Multi-arch push for TrueNAS / servers: make push REGISTRY_IMAGE=ghcr.io/<you>/unlist
push:
	docker buildx build --platform linux/amd64,linux/arm64 \
		-t $(REGISTRY_IMAGE):$(VERSION) -t $(REGISTRY_IMAGE):latest --push .
