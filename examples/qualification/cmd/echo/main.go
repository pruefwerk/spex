// The external custom.echo bundle supplies a schema and invocation only.
// Build the matching probe and an actual HTTP echo endpoint into one fixture image.
package main

import (
	"bytes"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"log"
	"net/http"
	"os"
	"time"
)

func main() {
	if len(os.Args) >= 2 && os.Args[1] == "serve" {
		addr := ":8080"
		if len(os.Args) == 3 {
			addr = os.Args[2]
		}
		srv := http.Server{Addr: addr, ReadHeaderTimeout: 5 * time.Second, Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.Method != "POST" {
				http.Error(w, "POST required", 405)
				return
			}
			io.Copy(w, io.LimitReader(r.Body, 1<<16))
		})}
		log.Fatal(srv.ListenAndServe())
	}
	if len(os.Args) < 3 || os.Args[1] != "custom-probe" || os.Args[2] != "run" {
		log.Fatal("expected custom-probe run")
	}
	input := flag.String("operation-file", "", "operation JSON")
	output := flag.String("result-file", "", "result JSON")
	timeout := flag.Duration("timeout", 30*time.Second, "HTTP deadline")
	flag.Duration("poll-interval", time.Second, "accepted for compatibility")
	if err := flag.CommandLine.Parse(os.Args[3:]); err != nil {
		log.Fatal(err)
	}
	var op struct {
		OperationID, OperationType, Provider string
		Binding                              struct{ With struct{ Endpoint string } }
		With                                 struct{ Message string }
	}
	data, err := os.ReadFile(*input)
	if err != nil || json.Unmarshal(data, &op) != nil || op.OperationType != "custom.echo" || op.Provider != "custom" || op.With.Message == "" || *timeout <= 0 {
		log.Fatal("invalid custom.echo operation")
	}
	client := http.Client{Timeout: *timeout, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	reply, err := client.Post(op.Binding.With.Endpoint, "text/plain", bytes.NewBufferString(op.With.Message))
	result := map[string]any{}
	if err == nil {
		defer reply.Body.Close()
		got, e := io.ReadAll(io.LimitReader(reply.Body, 1<<16))
		if e != nil || reply.StatusCode != 200 {
			err = fmt.Errorf("echo endpoint unavailable")
		} else {
			result["echoed"] = string(got)
		}
	}
	msg := map[string]any{"operationId": op.OperationID, "operationType": op.OperationType, "provider": op.Provider, "status": "passed", "result": result, "evidence": []any{}, "diagnostics": []any{}}
	if err != nil {
		msg["status"] = "failed"
		msg["diagnostics"] = []any{map[string]string{"severity": "error", "message": "echo request failed"}}
	}
	b, _ := json.Marshal(msg)
	if e := os.WriteFile(*output, b, 0600); e != nil {
		log.Fatal(e)
	}
	fmt.Println(string(b))
	if err != nil {
		os.Exit(1)
	}
}
