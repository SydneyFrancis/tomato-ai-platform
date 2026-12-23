FROM golang:1.26-alpine AS build
WORKDIR /src
COPY go.mod ./
COPY . .
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /out/mock-provider .

FROM gcr.io/distroless/static-debian12:nonroot
COPY --from=build /out/mock-provider /mock-provider
EXPOSE 9000
USER nonroot
HEALTHCHECK --interval=10s --timeout=3s --retries=3 CMD ["/mock-provider", "-healthcheck"]
ENTRYPOINT ["/mock-provider"]
