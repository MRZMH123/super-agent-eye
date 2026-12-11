package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"testing/fstest"
	"time"
)

func TestFrameLifecycle(t *testing.T) {
	s := newServer(fstest.MapFS{}, "127.0.0.1:8765")
	send := func(body string, code int) {
		r := httptest.NewRequest("POST", "http://"+s.host+"/api/v1/frame", strings.NewReader(body))
		r.Header.Set("Content-Type", "application/json")
		r.Header.Set("Origin", "http://"+s.host)
		w := httptest.NewRecorder()
		s.ServeHTTP(w, r)
		if w.Code != code {
			t.Fatalf("POST %s: got %d, expected %d", body, w.Code, code)
		}
	}
	if got := s.latest(time.Now()); got.Status != "idle" || got.Frame != nil {
		t.Fatal(got)
	}
	send(`{"status":"tracking","frame":{"timestampMs":5,"hands":[],"pointer":null}}`, 204)
	got := s.latest(time.Now())
	if got.Status != "tracking" || got.Sequence != 1 || len(got.Frame) == 0 {
		t.Fatal(got)
	}
	send(`{"status":"tracking","frame":{"timestampMs":6,"hands":[{}],"pointer":null}}`, 400)
	expired := s.latest(got.ReceivedAt.Add(frameTTL))
	if expired.Status != "stale" || expired.Frame != nil || expired.Sequence != got.Sequence {
		t.Fatal(expired)
	}
	send(`{"status":"stopped","frame":null}`, 204)
	w := httptest.NewRecorder()
	s.ServeHTTP(w, httptest.NewRequest("GET", "http://"+s.host+"/api/v1/frame", nil))
	var read snapshot
	if json.Unmarshal(w.Body.Bytes(), &read) != nil || read.Status != "stopped" || read.Sequence != 2 || string(read.Frame) != "null" {
		t.Fatal(w.Body.String())
	}
}

func TestServing(t *testing.T) {
	s := newServer(fstest.MapFS{
		"demo/index.html": {Data: []byte("camera")},
		"sdk/index.mjs":   {Data: []byte("export {}")},
		"secret":          {Data: []byte("outside runtime")},
	}, "127.0.0.1:8765")
	for _, test := range []struct {
		path string
		code int
	}{
		{"/", 302}, {"/demo/", 200}, {"/sdk/index.mjs", 200}, {"/sdk/", 404}, {"/sdk/../secret", 404}, {"/secret", 404},
	} {
		w := httptest.NewRecorder()
		s.ServeHTTP(w, httptest.NewRequest("GET", "http://"+s.host+test.path, nil))
		if w.Code != test.code {
			t.Errorf("%s: got %d", test.path, w.Code)
		}
	}
	for _, foreign := range []bool{true, false} {
		r := httptest.NewRequest("POST", "http://"+s.host+"/api/v1/frame", nil)
		if foreign {
			r.Host = "foreign.example"
		} else {
			r.Header.Set("Origin", "https://foreign.example")
		}
		w := httptest.NewRecorder()
		s.ServeHTTP(w, r)
		if w.Code != http.StatusForbidden {
			t.Fatal(w.Code)
		}
	}
}
