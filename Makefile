GO_IMAGE := golang:1.26-alpine
GO_SERVICES := gateway mock-provider

.PHONY: up down logs ps go-tidy go-test e2e

up:
	docker compose up -d --build

down:
	docker compose down

logs:
	docker compose logs -f --tail=100

ps:
	docker compose ps

# Go is not required on the host: tidy, vet and test run in the Go image.
go-tidy:
	@for s in $(GO_SERVICES); do \
		docker run --rm -v "$(CURDIR)/services/$$s":/src -w /src $(GO_IMAGE) go mod tidy || exit 1; \
	done

go-test:
	@for s in $(GO_SERVICES); do \
		docker run --rm -v "$(CURDIR)/services/$$s":/src -w /src $(GO_IMAGE) sh -c "go vet ./... && go test ./..." || exit 1; \
	done

e2e:
	./scripts/e2e_gateway.sh
