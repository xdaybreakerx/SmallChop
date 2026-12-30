package config

import (
	"fmt"
	"math"
	"net"
	"net/netip"
	"net/url"
	"os"
	"strconv"
	"strings"
	"time"

	"golang.org/x/time/rate"

	"gochop-it/internal/utils"
)

type RatePolicy struct {
	Rate  rate.Limit
	Burst int
}

type Timeouts struct {
	Request time.Duration
	Mongo   time.Duration
	Cache   time.Duration
	Startup time.Duration
}

func DefaultTimeouts() Timeouts {
	return Timeouts{Request: 3 * time.Second, Mongo: 2 * time.Second, Cache: 150 * time.Millisecond, Startup: 10 * time.Second}
}

const DefaultMetricsListenAddr = "127.0.0.1:9090"

const appPort = 8080

type Config struct {
	CacheEnabled      bool
	Timeouts          Timeouts
	PublicBaseURL     string
	MetricsListenAddr string
	TrustedProxies    []netip.Addr
	CreatePolicy      RatePolicy
	RedirectPolicy    RatePolicy
}

func Load() (Config, error) { return load(os.Getenv) }

func load(getenv func(string) string) (Config, error) {
	var cfg Config
	cfg.CacheEnabled = true
	switch getenv("CACHE_ENABLED") {
	case "", "true":
	case "false":
		cfg.CacheEnabled = false
	default:
		return cfg, fmt.Errorf("CACHE_ENABLED must be true or false")
	}
	base, err := url.Parse(getenv("PUBLIC_BASE_URL"))
	if err != nil || base == nil || (base.Scheme != "http" && base.Scheme != "https") ||
		base.Hostname() == "" || base.User != nil || base.Opaque != "" ||
		(base.Path != "" && base.Path != "/") || base.RawPath != "" || base.RawQuery != "" || base.ForceQuery ||
		base.Fragment != "" || strings.Contains(getenv("PUBLIC_BASE_URL"), "#") {
		return cfg, fmt.Errorf("PUBLIC_BASE_URL must be an absolute HTTP(S) origin without credentials, query, fragment, or path prefix")
	}
	if err := utils.CheckPort(base); err != nil {
		return cfg, fmt.Errorf("PUBLIC_BASE_URL has an %w", err)
	}
	cfg.PublicBaseURL = strings.TrimSuffix(base.String(), "/")
	cfg.MetricsListenAddr, err = parseMetricsListenAddr(getenv("METRICS_LISTEN_ADDR"))
	if err != nil {
		return cfg, err
	}
	if raw := getenv("TRUSTED_PROXY_IPS"); raw != "" {
		for _, value := range strings.Split(raw, ",") {
			ip, err := netip.ParseAddr(strings.TrimSpace(value))
			if err != nil || ip.Zone() != "" {
				return cfg, fmt.Errorf("TRUSTED_PROXY_IPS must contain exact IP addresses, not ranges or hostnames")
			}
			cfg.TrustedProxies = append(cfg.TrustedProxies, ip.Unmap())
		}
	}
	cfg.CreatePolicy, err = policy(getenv, "CREATE", 2, 4)
	if err != nil {
		return cfg, err
	}
	cfg.RedirectPolicy, err = policy(getenv, "REDIRECT", 10, 20)
	if err != nil {
		return cfg, err
	}
	cfg.Timeouts = DefaultTimeouts()
	for _, setting := range []struct {
		key   string
		value *time.Duration
	}{
		{"REQUEST_TIMEOUT", &cfg.Timeouts.Request}, {"MONGO_TIMEOUT", &cfg.Timeouts.Mongo},
		{"CACHE_TIMEOUT", &cfg.Timeouts.Cache}, {"STARTUP_TIMEOUT", &cfg.Timeouts.Startup},
	} {
		if raw := getenv(setting.key); raw != "" {
			duration, err := time.ParseDuration(raw)
			if err != nil || duration <= 0 || duration > time.Minute {
				return cfg, fmt.Errorf("%s must be a positive Go duration of at most 1m", setting.key)
			}
			*setting.value = duration
		}
	}
	return cfg, nil
}

func policy(getenv func(string) string, prefix string, defaultRate float64, defaultBurst int) (RatePolicy, error) {
	p := RatePolicy{Rate: rate.Limit(defaultRate), Burst: defaultBurst}
	if raw := getenv(prefix + "_RATE_PER_SECOND"); raw != "" {
		n, err := strconv.ParseFloat(raw, 64)
		if err != nil || math.IsNaN(n) || math.IsInf(n, 0) || n <= 0 {
			return p, fmt.Errorf("%s_RATE_PER_SECOND must be a finite positive number", prefix)
		}
		p.Rate = rate.Limit(n)
	}
	if raw := getenv(prefix + "_RATE_BURST"); raw != "" {
		n, err := strconv.Atoi(raw)
		if err != nil || n < 1 {
			return p, fmt.Errorf("%s_RATE_BURST must be a positive integer", prefix)
		}
		p.Burst = n
	}
	return p, nil
}

func parseMetricsListenAddr(raw string) (string, error) {
	if raw == "" {
		return DefaultMetricsListenAddr, nil
	}
	host, portStr, err := net.SplitHostPort(raw)
	if err != nil {
		return "", fmt.Errorf("METRICS_LISTEN_ADDR must be host:port with an empty host or IP address and a port from 1 to 65535")
	}
	port, err := strconv.ParseUint(portStr, 10, 16)
	if err != nil || port == 0 || strconv.FormatUint(port, 10) != portStr {
		return "", fmt.Errorf("METRICS_LISTEN_ADDR port must be an integer from 1 to 65535")
	}
	if port == appPort {
		return "", fmt.Errorf("METRICS_LISTEN_ADDR must not use application port %d", appPort)
	}
	if host == "" {
		if raw != ":"+portStr {
			return "", fmt.Errorf("METRICS_LISTEN_ADDR must be host:port with an empty host or IP address and a port from 1 to 65535")
		}
		return ":" + portStr, nil
	}
	ip, err := netip.ParseAddr(host)
	if err != nil || ip.Zone() != "" || ip.Is4In6() || (strings.HasPrefix(raw, "[") && ip.Is4()) {
		return "", fmt.Errorf("METRICS_LISTEN_ADDR host must be empty or an IP address without a zone")
	}
	return net.JoinHostPort(ip.String(), portStr), nil
}
