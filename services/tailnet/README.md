# CIOS Tailnet Sidecar (`cios-tailnet`)

Embedded Go `tsnet` HTTPS reverse proxy for **CIOS Mobile Access** (Option B).
Exposes the local loopback CIOS FastAPI server (`http://127.0.0.1:<port>`) over
a private Tailscale tailnet with automatic Tailscale TLS certificates, without
opening any public port or requiring system-wide Tailscale CLI configuration.

## Security Guarantees

- **Loopback-only target**: `--target` MUST be `http://127.0.0.1:<port>`,
  `http://localhost:<port>`, or `http://[::1]:<port>`. Non-loopback targets are
  refused at startup.
- **No desktop impersonation**: Strips any incoming `X-CIOS-Install-Token`
  header and stamps `X-CIOS-Tailnet-Proxy: 1` on every proxied request so mobile
  clients must always authenticate with a real CIOS user session (JWT / HttpOnly
  cookie).
- **TLS over WireGuard**: Listens exclusively via `tsnet.Server.ListenTLS("tcp", ":443")`
  using Tailscale's managed MagicDNS certificate.

## Stdout Event Protocol

Single-line JSON events emitted on stdout for `TailnetManager` in `apps/api`:

- `{"event":"needs_auth","authUrl":"https://login.tailscale.com/..."}`
- `{"event":"connected","tailnetUrl":"https://<fqdn>"}`
- `{"event":"error","message":"..."}`

## Building

Requires Go 1.23+:

```bash
cd services/tailnet
go mod tidy
go test ./...
go build -trimpath -ldflags "-s -w" -o bin/cios-tailnet .
```

Or via the desktop workspace script:

```bash
npm run build:tailnet --prefix apps/desktop
```
