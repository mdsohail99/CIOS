package main

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
)

func TestValidateTarget(t *testing.T) {
	valid := []string{
		"http://127.0.0.1:8000",
		"http://localhost:8000",
		"http://[::1]:8000",
	}
	for _, raw := range valid {
		u, err := validateTarget(raw)
		if err != nil {
			t.Fatalf("expected %q to be valid, got error: %v", raw, err)
		}
		if u.Scheme != "http" {
			t.Fatalf("expected http scheme for %q, got %q", raw, u.Scheme)
		}
	}

	invalid := []string{
		"",
		"http://192.168.1.10:8000",
		"http://10.0.0.5:8000",
		"http://example.com:8000",
		"https://127.0.0.1:8000",
		"http://127.0.0.1",
		"http://user:pass@127.0.0.1:8000",
		"http://127.0.0.1:8000/api",
		"http://127.0.0.1:8000?x=1",
		"not-a-url",
	}
	for _, raw := range invalid {
		if _, err := validateTarget(raw); err == nil {
			t.Fatalf("expected %q to be rejected", raw)
		}
	}
}

func TestValidateHostname(t *testing.T) {
	for _, tc := range []struct {
		in   string
		want string
	}{
		{"cios", "cios"},
		{"CIOS-Home-1", "cios-home-1"},
		{"a", "a"},
	} {
		got, err := validateHostname(tc.in)
		if err != nil {
			t.Fatalf("expected %q to be valid: %v", tc.in, err)
		}
		if got != tc.want {
			t.Fatalf("validateHostname(%q) = %q, want %q", tc.in, got, tc.want)
		}
	}

	for _, bad := range []string{"", "-cios", "cios-", "cios.local", "cios_1", strings.Repeat("a", 64)} {
		if _, err := validateHostname(bad); err == nil {
			t.Fatalf("expected %q to be rejected", bad)
		}
	}
}

func TestReverseProxyStripsInstallTokenAndSetsHeaders(t *testing.T) {
	var (
		gotInstallToken string
		gotProxyHeader  string
		gotFwdProto     string
		gotFwdHost      string
		gotHost         string
	)
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotInstallToken = r.Header.Get("X-CIOS-Install-Token")
		gotProxyHeader = r.Header.Get("X-CIOS-Tailnet-Proxy")
		gotFwdProto = r.Header.Get("X-Forwarded-Proto")
		gotFwdHost = r.Header.Get("X-Forwarded-Host")
		gotHost = r.Host
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte("ok"))
	}))
	defer backend.Close()

	targetURL, err := url.Parse(backend.URL)
	if err != nil {
		t.Fatalf("parse backend URL: %v", err)
	}
	fqdn := "cios.example.ts.net"
	proxy := newReverseProxy(targetURL, fqdn)

	req := httptest.NewRequest(http.MethodGet, "https://"+fqdn+"/api/v1/health", nil)
	req.Header.Set("X-CIOS-Install-Token", "spoofed-desktop-secret")
	req.Header.Set("X-CIOS-Tailnet-Proxy", "0")
	rec := httptest.NewRecorder()

	proxy.ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d", rec.Code)
	}
	if gotInstallToken != "" {
		t.Fatalf("expected X-CIOS-Install-Token to be stripped, got %q", gotInstallToken)
	}
	if gotProxyHeader != "1" {
		t.Fatalf("expected X-CIOS-Tailnet-Proxy=1, got %q", gotProxyHeader)
	}
	if gotFwdProto != "https" {
		t.Fatalf("expected X-Forwarded-Proto=https, got %q", gotFwdProto)
	}
	if gotFwdHost != fqdn {
		t.Fatalf("expected X-Forwarded-Host=%q, got %q", fqdn, gotFwdHost)
	}
	if gotHost != fqdn {
		t.Fatalf("expected Host=%q, got %q", fqdn, gotHost)
	}
}

func TestEmitEventJSON(t *testing.T) {
	var buf bytes.Buffer
	emitEvent(&buf, statusEvent{Event: "needs_auth", AuthURL: "https://login.tailscale.com/a/123&x=1"})
	line := strings.TrimSpace(buf.String())
	if strings.Contains(line, `\u0026`) {
		t.Fatalf("expected unescaped URL ampersand, got %s", line)
	}
	var decoded map[string]string
	if err := json.Unmarshal([]byte(line), &decoded); err != nil {
		t.Fatalf("invalid JSON event: %v", err)
	}
	if decoded["event"] != "needs_auth" || decoded["authUrl"] != "https://login.tailscale.com/a/123&x=1" {
		t.Fatalf("unexpected decoded event: %+v", decoded)
	}
}
