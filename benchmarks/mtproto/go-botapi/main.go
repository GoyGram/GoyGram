package main

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/url"
	"os"
	"sync"
	"sync/atomic"
	"time"

	"github.com/go-telegram/bot"
	"github.com/go-telegram/bot/models"
)

type params struct {
	ChatID          int64                        `json:"chat_id"`
	MessageID       int                          `json:"message_id"`
	CallbackQueryID string                       `json:"callback_query_id"`
	Text            string                       `json:"text"`
	ParseMode       models.ParseMode             `json:"parse_mode"`
	ReplyMarkup     *models.InlineKeyboardMarkup `json:"reply_markup"`
}
type batch struct {
	Method      string `json:"method"`
	Params      params `json:"params"`
	Requests    int    `json:"requests"`
	Concurrency int    `json:"concurrency"`
}

func (b batch) run(api *bot.Bot) (map[string]any, error) {
	if b.Requests < 1 || b.Concurrency < 1 {
		return nil, errors.New("invalid batch size")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 90*time.Second)
	defer cancel()
	p := b.Params
	var reply models.ReplyMarkup
	if p.ReplyMarkup != nil {
		reply = p.ReplyMarkup
	}
	call := func() (any, error) {
		switch b.Method {
		case "getMe":
			return api.GetMe(ctx)
		case "getChat":
			return api.GetChat(ctx, &bot.GetChatParams{ChatID: p.ChatID})
		case "sendMessage":
			return api.SendMessage(ctx, &bot.SendMessageParams{ChatID: p.ChatID, Text: p.Text, ParseMode: p.ParseMode, ReplyMarkup: reply})
		case "editMessageReplyMarkup":
			return api.EditMessageReplyMarkup(ctx, &bot.EditMessageReplyMarkupParams{ChatID: p.ChatID, MessageID: p.MessageID, ReplyMarkup: reply})
		case "answerCallbackQuery":
			return api.AnswerCallbackQuery(ctx, &bot.AnswerCallbackQueryParams{CallbackQueryID: p.CallbackQueryID, Text: p.Text})
		case "deleteMessage":
			return api.DeleteMessage(ctx, &bot.DeleteMessageParams{ChatID: p.ChatID, MessageID: p.MessageID})
		default:
			return nil, fmt.Errorf("no public one-shot method for %s", b.Method)
		}
	}
	var result any
	times := make([]int64, b.Requests)
	var index atomic.Int64
	var wg sync.WaitGroup
	var first error
	var once sync.Once
	worker := func() {
		for {
			i := int(index.Add(1)) - 1
			if i >= b.Requests {
				return
			}
			t := time.Now()
			reply, err := call()
			if err != nil {
				once.Do(func() { first = err })
				return
			}
			times[i] = time.Since(t).Nanoseconds()
			if i == 0 {
				result = reply
			}
		}
	}
	start := time.Now()
	if b.Concurrency == 1 {
		worker()
	} else {
		for w := 0; w < b.Concurrency; w++ {
			wg.Go(worker)
		}
		wg.Wait()
	}
	if first != nil {
		return nil, first
	}
	return map[string]any{"result": result, "elapsed_ns": time.Since(start).Nanoseconds(), "latencies_ns": times, "version": "1.31.1"}, nil
}
func main() {
	if len(os.Args) != 2 {
		panic("usage: botapi http://127.0.0.1:port")
	}
	u, err := url.Parse(os.Args[1])
	if err != nil || u.Scheme != "http" || u.Hostname() != "127.0.0.1" {
		panic("loopback only")
	}
	token := os.Getenv("BOT_BENCH_TOKEN")
	if token == "" {
		token = "12345:local-test-only"
	}
	if token != "12345:local-test-only" && token != "12345:00000000000000000000000000000000000" {
		panic("synthetic fixture token required")
	}
	api, err := bot.New(token, bot.WithServerURL(u.String()), bot.WithSkipGetMe())
	if err != nil {
		panic(err)
	}
	stdin := bufio.NewScanner(os.Stdin)
	stdin.Buffer(make([]byte, 65536), 2*1024*1024)
	out := json.NewEncoder(os.Stdout)
	for stdin.Scan() {
		var b batch
		err := json.Unmarshal(stdin.Bytes(), &b)
		var result map[string]any
		if err == nil {
			result, err = b.run(api)
		}
		if err != nil {
			result = map[string]any{"error": err.Error()}
		}
		if err := out.Encode(result); err != nil {
			panic(err)
		}
	}
	if err := stdin.Err(); err != nil {
		panic(err)
	}
}
