// The launcher serves the portable directory and the latest camera result on loopback.
package main

import (
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"io/fs"
	"log"
	"mime"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"time"
)

const frameTTL = 2 * time.Second

type snapshot struct {
	SchemaVersion int             `json:"schemaVersion"`
	Status        string          `json:"status"`
	Sequence      uint64          `json:"sequence"`
	ReceivedAt    *time.Time      `json:"receivedAt"`
	Frame         json.RawMessage `json:"frame"`
}

type server struct {
	files fs.FS
	host  string
	mu    sync.RWMutex
	last  snapshot
}

func newServer(files fs.FS, host string) *server {
	return &server{files: files, host: host, last: snapshot{SchemaVersion: 1, Status: "idle"}}
}

func (s *server) latest(now time.Time) snapshot {
	s.mu.RLock()
	defer s.mu.RUnlock()
	value := s.last
	if value.Status == "tracking" && now.Sub(*value.ReceivedAt) >= frameTTL {
		value.Status = "stale"
		value.Frame = nil
	}
	return value
}

type update struct {
	Status string          `json:"status"`
	Frame  json.RawMessage `json:"frame"`
}

func validUpdate(u update) bool {
	if u.Status == "stopped" {
		return string(u.Frame) == "null"
	}
	if u.Status != "tracking" {
		return false
	}
	var frame struct {
		TimestampMs *float64 `json:"timestampMs"`
		Hands       *[]struct {
			Landmarks []struct{ X, Y, Z *float64 }
		} `json:"hands"`
		Pointer json.RawMessage `json:"pointer"`
	}
	if json.Unmarshal(u.Frame, &frame) != nil || frame.TimestampMs == nil ||
		frame.Hands == nil || len(*frame.Hands) > 2 || len(frame.Pointer) == 0 {
		return false
	}
	for _, hand := range *frame.Hands {
		if len(hand.Landmarks) != 21 {
			return false
		}
		for _, point := range hand.Landmarks {
			if point.X == nil || point.Y == nil || point.Z == nil {
				return false
			}
		}
	}
	return true
}

func (s *server) receive(w http.ResponseWriter, r *http.Request) {
	if origin := r.Header.Get("Origin"); origin != "" && origin != "http://"+s.host {
		http.Error(w, "same-origin requests only", http.StatusForbidden)
		return
	}
	mediaType, _, _ := mime.ParseMediaType(r.Header.Get("Content-Type"))
	if mediaType != "application/json" {
		http.Error(w, "expected application/json", http.StatusUnsupportedMediaType)
		return
	}
	raw, err := io.ReadAll(http.MaxBytesReader(w, r.Body, 64<<10))
	if err != nil {
		http.Error(w, "invalid or oversized body", http.StatusBadRequest)
		return
	}
	var message update
	if json.Unmarshal(raw, &message) != nil || !validUpdate(message) {
		http.Error(w, "invalid frame update", http.StatusBadRequest)
		return
	}
	s.mu.Lock()
	now := time.Now()
	s.last = snapshot{SchemaVersion: 1, Status: message.Status, Sequence: s.last.Sequence + 1,
		ReceivedAt: &now, Frame: message.Frame}
	s.mu.Unlock()
	w.WriteHeader(http.StatusNoContent)
}

func (s *server) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if r.Host != s.host {
		http.Error(w, "unknown host", http.StatusForbidden)
		return
	}
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.Header().Set("Cross-Origin-Resource-Policy", "same-origin")
	if r.URL.Path == "/api/v1/frame" {
		w.Header().Set("Cache-Control", "no-store")
		if r.Method == http.MethodPost {
			s.receive(w, r)
			return
		}
		if r.Method == http.MethodGet {
			w.Header().Set("Content-Type", "application/json; charset=utf-8")
			_ = json.NewEncoder(w).Encode(s.latest(time.Now()))
			return
		}
		w.Header().Set("Allow", "GET, POST")
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	if r.Method != http.MethodGet && r.Method != http.MethodHead {
		w.Header().Set("Allow", "GET, HEAD")
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	if r.URL.Path == "/" {
		http.Redirect(w, r, "/demo/", http.StatusFound)
		return
	}
	name := strings.TrimPrefix(r.URL.Path, "/")
	if name == "demo/" {
		name = "demo/index.html"
	}
	dir, _, _ := strings.Cut(name, "/")
	if (dir != "demo" && dir != "sdk" && dir != "vendor") || !fs.ValidPath(name) || strings.ContainsAny(name, "\\:") {
		http.NotFound(w, r)
		return
	}
	info, err := fs.Stat(s.files, name)
	if err != nil || !info.Mode().IsRegular() {
		http.NotFound(w, r)
		return
	}
	switch path.Ext(name) {
	case ".mjs", ".js":
		w.Header().Set("Content-Type", "text/javascript; charset=utf-8")
	case ".wasm":
		w.Header().Set("Content-Type", "application/wasm")
	case ".task":
		w.Header().Set("Content-Type", "application/octet-stream")
	}
	http.ServeFileFS(w, r, s.files, name)
}

func openBrowser(url string) error {
	var cmd *exec.Cmd
	switch runtime.GOOS {
	case "windows":
		cmd = exec.Command("rundll32.exe", "url.dll,FileProtocolHandler", url)
	case "darwin":
		cmd = exec.Command("open", url)
	default:
		cmd = exec.Command("xdg-open", url)
	}
	if err := cmd.Start(); err != nil {
		return err
	}
	go cmd.Wait()
	return nil
}

func run(root string, port int, noBrowser bool) error {
	if root == "" {
		executable, err := os.Executable()
		if err != nil {
			return err
		}
		root = filepath.Dir(executable)
	}
	files := os.DirFS(root)
	for _, name := range []string{"demo/index.html", "sdk/index.mjs", "vendor/mediapipe/hand_landmarker.task", "vendor/mediapipe/vision_bundle.mjs"} {
		if _, err := fs.Stat(files, name); err != nil {
			return fmt.Errorf("缺少 %s，请先完整解压资源包。", name)
		}
	}
	listener, err := net.Listen("tcp4", fmt.Sprintf("127.0.0.1:%d", port))
	if err != nil {
		return fmt.Errorf("无法监听 127.0.0.1:%d。若已启动，请使用原窗口，或以 -port 指定空闲端口。%w", port, err)
	}
	defer listener.Close()
	host := listener.Addr().String()
	url := "http://" + host + "/demo/"
	fmt.Printf("Super Agent Eye · 手势识别底座\n\n浏览器面板  %s\n本机接口    http://%s/api/v1/frame\n\n关闭此窗口或按 Ctrl+C 退出。\n", url, host)
	if !noBrowser {
		if err := openBrowser(url); err != nil {
			fmt.Printf("请手动在浏览器打开 %s\n", url)
		}
	}
	httpServer := &http.Server{Handler: newServer(files, host), ReadHeaderTimeout: 5 * time.Second,
		ReadTimeout: 10 * time.Second, IdleTimeout: time.Minute, MaxHeaderBytes: 16 << 10}
	return httpServer.Serve(listener)
}

func main() {
	port := flag.Int("port", 8765, "local port (0 selects an available port)")
	root := flag.String("root", "", "resource directory (default: directory containing launcher)")
	noBrowser := flag.Bool("no-browser", false, "do not open the browser")
	flag.Parse()
	if err := run(*root, *port, *noBrowser); err != nil && !errors.Is(err, http.ErrServerClosed) {
		log.Print(err)
		if !*noBrowser && runtime.GOOS == "windows" {
			fmt.Print("按回车键关闭窗口。")
			_, _ = fmt.Scanln()
		}
		os.Exit(1)
	}
}
