package repository

import (
	"errors"
	"net"

	"go.mongodb.org/mongo-driver/v2/mongo"
	"go.mongodb.org/mongo-driver/v2/x/mongo/driver/topology"
)

// errInvalidConnection marks client options the driver rejected before any I/O.
var errInvalidConnection = errors.New("invalid MongoDB connection settings")

// StartupFailureReason reduces a NewMongoRepo error to a fixed category that is safe to log.
// Driver messages can contain the connection string, so callers must not log them directly.
func StartupFailureReason(err error) string {
	if errors.Is(err, errInvalidConnection) {
		return "invalid_configuration"
	}
	if reason := connectionFailureReason(err); reason != "" {
		return reason
	}
	// Server selection ends in a timeout; the underlying cause is kept per server.
	var selection topology.ServerSelectionError
	if errors.As(err, &selection) {
		for _, server := range selection.Desc.Servers {
			if reason := connectionFailureReason(server.LastError); reason != "" {
				return reason
			}
		}
	}
	if mongo.IsTimeout(err) {
		return "timeout"
	}
	return "unknown"
}

func connectionFailureReason(err error) string {
	var serverError mongo.ServerError
	if errors.As(err, &serverError) && serverError.HasErrorCode(18) { // AuthenticationFailed
		return "authentication"
	}
	var dnsError *net.DNSError
	if errors.As(err, &dnsError) {
		return "dns"
	}
	var networkError *net.OpError
	if errors.As(err, &networkError) && !networkError.Timeout() {
		return "connection"
	}
	return ""
}
