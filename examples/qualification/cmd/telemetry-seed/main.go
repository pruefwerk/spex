// Create only the requested single-partition topics and verify optional retained data.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"log"
	"os"
	"time"

	"github.com/segmentio/kafka-go"
)

func main() {
	ctx, cancel := context.WithTimeout(context.Background(), 25*time.Second)
	defer cancel()
	if len(os.Args) != 5 {
		log.Fatal("expected broker, stream topic, archive topic and archive ID")
	}
	addr, stream, history, seed := os.Args[1], os.Args[2], os.Args[3], os.Args[4]
	if stream == history || (history == "") != (seed == "") {
		log.Fatal("inconsistent topic request")
	}
	client := kafka.Client{Addr: kafka.TCP(addr)}
	var topics []kafka.TopicConfig
	for _, topic := range []string{stream, history} {
		if topic != "" {
			topics = append(topics, kafka.TopicConfig{Topic: topic, NumPartitions: 1, ReplicationFactor: 1})
		}
	}
	created, err := client.CreateTopics(ctx, &kafka.CreateTopicsRequest{Topics: topics})
	if err != nil {
		log.Fatal(err)
	}
	for _, err := range created.Errors {
		if err != nil {
			log.Fatal(err)
		}
	}
	if history == "" {
		return
	}
	raw, err := json.Marshal(map[string]string{"correlationId": seed})
	if err != nil {
		log.Fatal(err)
	}
	msg := kafka.Message{Key: []byte(seed), Value: raw}
	w := kafka.Writer{Addr: client.Addr, Topic: history, RequiredAcks: kafka.RequireAll, BatchSize: 1}
	if err := w.WriteMessages(ctx, msg); err != nil {
		log.Fatal(err)
	}
	if err := w.Close(); err != nil {
		log.Fatal(err)
	}
	r := kafka.NewReader(kafka.ReaderConfig{Brokers: []string{addr}, Topic: history, Partition: 0, MinBytes: 1, MaxBytes: 1 << 20})
	defer r.Close()
	got, err := r.ReadMessage(ctx)
	if err != nil || string(got.Value) != string(msg.Value) {
		log.Fatalf("seed mismatch: %v", err)
	}
	fmt.Printf("%s/%d@%d", history, got.Partition, got.Offset)
}
