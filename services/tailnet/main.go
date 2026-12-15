// Command cios-tailnet runs an embedded Tailscale tsnet HTTPS reverse proxy
// forwarding mobile Tailnet traffic to the local loopback CIOS FastAPI server.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"os/signal"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"syscall"
	"time"

	"tailscale.com/ipn"
	"tailscale.com/tsnet"
)

var hostnamePattern = regexp.MustCompile(`^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$`)

type statusEvent struct {
	Event      string `json:"event"`
	AuthURL    string `json:"authUrl,omitempty"`
	TailnetURL string `json:"tailnetUrl,omitempty"`
	Message    string `json:"message,omitempty"`
}

var emitMu sync.Mutex

func emitEvent(w io.Writer, ev statusEvent) {
	emitMu.Lock()
	defer emitMu.Unlock()
	enc := json.NewEncoder(w)
	enc.SetEscapeHTML(false)
	_ = enc.Encode(ev)
}

func validateTarget(raw string) (*url.URL, error) {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		return nil, errors.New("target URL is required")
	}
	u, err := url.Parse(trimmed)
	if err != nil {
		return nil, fmt.Errorf("invalid target URL: %w", err)
	}
	if u.Scheme != "http" {
		return nil, fmt.Errorf("target scheme must be http, got %q", u.Scheme)
	}
	if u.User != nil {
		return nil, errors.New("target URL must not contain credentials")
	}
	host := u.Hostname()
	if host == "" {
		return nil, errors.New("target URL must include a host")
	}
	if !isLoopbackHost(host) {
		return nil, fmt.Errorf("refusing non-loopback target host %q", host)
	}
	if u.Port() == "" {
		return nil, errors.New("target URL must include an explicit port")
	}
	if u.Path != "" && u.Path != "/" {
		return nil, errors.New("target URL must not include a path")
	}
	if u.RawQuery != "" || u.Fragment != "" {
		return nil, errors.New("target URL must not include query or fragment")
	}
	return u, nil
}

func isLoopbackHost(host string) bool {
	lower := strings.ToLower(strings.TrimSpace(host))
	if lower == "localhost" {
		return true
	}
	ip := net.ParseIP(lower)
	return ip != nil && ip.IsLoopback()
}

func validateHostname(raw string) (string, error) {
	cleaned := strings.ToLower(strings.TrimSpace(raw))
	if !hostnamePattern.MatchString(cleaned) {
		return "", fmt.Errorf("invalid tailnet hostname %q: must be 1-63 lowercase DNS label characters", raw)
	}
	return cleaned, nil
}

func defaultStateDir() (string, error) {
	base, err := os.UserConfigDir()
	if err != nil {
		return "", fmt.Errorf("resolve user config dir: %w", err)
	}
	return filepath.Join(base, "CIOS", "tailnet-state"), nil
}

func newReverseProxy(target *url.URL, fqdn string) *httputil.ReverseProxy {
	proxy := &httputil.ReverseProxy{
		Rewrite: func(pr *httputil.ProxyRequest) {
			pr.SetURL(target)
			pr.SetXForwarded()
			// Never allow mobile traffic to impersonate the local Tauri desktop shell.
			pr.Out.Header.Del("X-CIOS-Install-Token")
			pr.Out.Header.Del("X-CIOS-Tailnet-Proxy")
			pr.Out.Header.Set("X-CIOS-Tailnet-Proxy", "1")
			pr.Out.Header.Set("X-Forwarded-Proto", "https")
			pr.Out.Header.Set("X-Forwarded-Host", fqdn)
			pr.Out.Host = fqdn
		},
		ErrorHandler: func(w http.ResponseWriter, _ *http.Request, err error) {
			if errors.Is(err, context.Canceled) {
				return
			}
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(http.StatusBadGateway)
			_, _ = w.Write([]byte(`{"code":"BAD_GATEWAY","message":"Local CIOS API is unreachable"}`))
		},
	}
	return proxy
}

func envOrDefault(key, fallback string) string {
	if v := strings.TrimSpace(os.Getenv(key)); v != "" {
		return v
	}
	return fallback
}

func main() {
	targetFlag := flag.String(
		"target",
		envOrDefault("CIOS_TAILNET_TARGET", "http://127.0.0.1:8000"),
		"Loopback HTTP URL of the local CIOS API (must be 127.0.0.1 or localhost)",
	)
	hostnameFlag := flag.String(
		"hostname",
		envOrDefault("CIOS_TAILNET_HOSTNAME", "cios"),
		"Tailnet MagicDNS hostname label",
	)
	stateDirFlag := flag.String(
		"state-dir",
		envOrDefault("CIOS_TAILNET_STATE_DIR", ""),
		"Directory for persistent tsnet node state",
	)
	flag.Parse()

	targetURL, err := validateTarget(*targetFlag)
	if err != nil {
		emitEvent(os.Stdout, statusEvent{Event: "error", Message: err.Error()})
		os.Exit(2)
	}

	hostname, err := validateHostname(*hostnameFlag)
	if err != nil {
		emitEvent(os.Stdout, statusEvent{Event: "error", Message: err.Error()})
		os.Exit(2)
	}

	stateDir := strings.TrimSpace(*stateDirFlag)
	if stateDir == "" {
		stateDir, err = defaultStateDir()
		if err != nil {
			emitEvent(os.Stdout, statusEvent{Event: "error", Message: err.Error()})
			os.Exit(1)
		}
	}
	if err := os.MkdirAll(stateDir, 0o700); err != nil {
		emitEvent(os.Stdout, statusEvent{Event: "error", Message: fmt.Sprintf("create state dir: %v", err)})
		os.Exit(1)
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	srv := &tsnet.Server{
		Hostname: hostname,
		Dir:      stateDir,
		Logf:     func(string, ...any) {},
	}
	if err := srv.Start(); err != nil {
		emitEvent(os.Stdout, statusEvent{Event: "error", Message: fmt.Sprintf("start tsnet: %v", err)})
		os.Exit(1)
	}
	defer func() { _ = srv.Close() }()

	lc, err := srv.LocalClient()
	if err != nil {
		emitEvent(os.Stdout, statusEvent{Event: "error", Message: fmt.Sprintf("tsnet local client: %v", err)})
		os.Exit(1)
	}

	watchCtx, cancelWatch := context.WithCancel(ctx)
	defer cancelWatch()
	go func() {
		watcher, watchErr := lc.WatchIPNBus(watchCtx, ipn.NotifyInitialState)
		if watchErr != nil {
			return
		}
		defer watcher.Close()
		var lastAuthURL string
		for {
			n, nextErr := watcher.Next()
			if nextErr != nil {
				return
			}
			if n.BrowseToURL != nil && *n.BrowseToURL != "" && *n.BrowseToURL != lastAuthURL {
				lastAuthURL = *n.BrowseToURL
				emitEvent(os.Stdout, statusEvent{Event: "needs_auth", AuthURL: lastAuthURL})
			}
		}
	}()

	st, err := srv.Up(ctx)
	if err != nil {
		if ctx.Err() != nil {
			return
		}
		emitEvent(os.Stdout, statusEvent{Event: "error", Message: fmt.Sprintf("tsnet up failed: %v", err)})
		os.Exit(1)
	}

	fqdn := ""
	if st != nil && st.Self != nil {
		fqdn = strings.TrimSuffix(strings.TrimSpace(st.Self.DNSName), ".")
	}
	if fqdn == "" {
		if domains := srv.CertDomains(); len(domains) > 0 {
			fqdn = strings.TrimSuffix(strings.TrimSpace(domains[0]), ".")
		}
	}
	if fqdn == "" {
		emitEvent(os.Stdout, statusEvent{
			Event:   "error",
			Message: "Tailscale MagicDNS FQDN is unavailable; enable MagicDNS and HTTPS Certificates in your tailnet",
		})
		os.Exit(1)
	}

	ln, err := srv.ListenTLS("tcp", ":443")
	if err != nil {
		emitEvent(os.Stdout, statusEvent{
			Event:   "error",
			Message: fmt.Sprintf("listen HTTPS on tailnet: %v (ensure HTTPS Certificates are enabled in Tailscale admin)", err),
		})
		os.Exit(1)
	}
	defer func() { _ = ln.Close() }()

	httpSrv := &http.Server{
		Handler:           newReverseProxy(targetURL, fqdn),
		ReadHeaderTimeout: 15 * time.Second,
	}

	emitEvent(os.Stdout, statusEvent{
		Event:      "connected",
		TailnetURL: "https://" + fqdn,
	})

	serveErrCh := make(chan error, 1)
	go func() {
		serveErrCh <- httpSrv.Serve(ln)
	}()

	select {
	case <-ctx.Done():
		shutdownCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		_ = httpSrv.Shutdown(shutdownCtx)
	case serveErr := <-serveErrCh:
		if serveErr != nil && !errors.Is(serveErr, http.ErrServerClosed) {
			emitEvent(os.Stdout, statusEvent{Event: "error", Message: fmt.Sprintf("proxy server error: %v", serveErr)})
			os.Exit(1)
		}
	}
}
