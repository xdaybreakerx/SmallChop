package repository

import (
	"context"
	"errors"
	"fmt"
	"net"
	"testing"
	"time"

	"go.mongodb.org/mongo-driver/v2/mongo"
	"go.mongodb.org/mongo-driver/v2/mongo/options"
)

// pingFailure returns the error a real driver client reports for an unusable address.
func pingFailure(t *testing.T, address string) error {
	t.Helper()
	client, err := mongo.Connect(options.Client().ApplyURI("mongodb://" + address))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = client.Disconnect(context.Background()) })
	ctx, cancel := context.WithTimeout(context.Background(), 500*time.Millisecond)
	defer cancel()
	err = client.Ping(ctx, nil)
	if err == nil {
		t.Fatal("ping unexpectedly succeeded")
	}
	return databaseError(err)
}

func TestStartupFailureReasonFromDriver(t *testing.T) {
	closed, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	refused := closed.Addr().String()
	_ = closed.Close()

	silent, err := net.Listen("tcp", "127.0.0.1:0") // Accepts connections but never replies.
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = silent.Close() }()

	for want, address := range map[string]string{
		"connection": refused,
		"timeout":    silent.Addr().String(),
	} {
		if err := pingFailure(t, address); StartupFailureReason(err) != want {
			t.Errorf("reason = %q, want %q (%v)", StartupFailureReason(err), want, err)
		}
	}
}

func TestStartupFailureReasonDNS(t *testing.T) {
	// The reserved .invalid TLD never resolves, but an offline resolver may only time out.
	err := pingFailure(t, "mongo.invalid:27017")
	if reason := StartupFailureReason(err); reason != "dns" && reason != "timeout" {
		t.Fatalf("reason = %q (%v)", reason, err)
	}
}

func TestStartupFailureReasonCategories(t *testing.T) {
	for _, test := range []struct {
		err  error
		want string
	}{
		{databaseError(mongo.CommandError{Code: 18, Name: "AuthenticationFailed"}), "authentication"},
		{&net.OpError{Op: "dial", Err: &net.DNSError{Name: "mongo", IsNotFound: true}}, "dns"},
		{context.DeadlineExceeded, "timeout"},
		{errors.New("unclassified"), "unknown"},
	} {
		if got := StartupFailureReason(fmt.Errorf("startup: %w", test.err)); got != test.want {
			t.Errorf("%v: reason = %q, want %q", test.err, got, test.want)
		}
	}
}

func TestMalformedCredentialsAreInvalidConfiguration(t *testing.T) {
	t.Setenv("MONGO_APP_USERNAME", "app")
	t.Setenv("MONGO_APP_PASSWORD", "unescaped%zz@secret")
	t.Setenv("MONGO_DB_NAME", "urls")
	_, err := NewMongoRepo(context.Background())
	if err == nil || StartupFailureReason(err) != "invalid_configuration" {
		t.Fatalf("reason = %q", StartupFailureReason(err))
	}
}
