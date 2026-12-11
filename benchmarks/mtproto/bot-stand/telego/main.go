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

	"github.com/mymmrac/telego"
)

type params struct {
	ChatID          int64                        `json:"chat_id"`
	MessageID       int                          `json:"message_id"`
	CallbackQueryID string                       `json:"callback_query_id"`
	Text            string                       `json:"text"`
	ParseMode       string                       `json:"parse_mode"`
	Limit           int                          `json:"limit"`
	Timeout         int                          `json:"timeout"`
	ReplyMarkup     *telego.InlineKeyboardMarkup `json:"reply_markup"`
}

type batch struct {
	Method      string `json:"method"`
	Params      params `json:"params"`
	Requests    int    `json:"requests"`
	Concurrency int    `json:"concurrency"`
}

func execute(b *telego.Bot, request batch) (map[string]any, error) {
	if request.Requests < 1 || request.Concurrency < 1 {
		return nil, errors.New("invalid batch size")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 90*time.Second)
	defer cancel()
	p := request.Params
	chat := telego.ChatID{ID: p.ChatID}
	call := func() (any, error) {
		switch request.Method {
		case "getMe":
			return b.GetMe(ctx)
		case "sendMessage":
			var markup telego.ReplyMarkup
			if p.ReplyMarkup != nil {
				markup = p.ReplyMarkup
			}
			return b.SendMessage(ctx, &telego.SendMessageParams{ChatID: chat, Text: p.Text, ParseMode: p.ParseMode, ReplyMarkup: markup})
		case "editMessageReplyMarkup":
			return b.EditMessageReplyMarkup(ctx, &telego.EditMessageReplyMarkupParams{ChatID: chat, MessageID: p.MessageID, ReplyMarkup: p.ReplyMarkup})
		case "answerCallbackQuery":
			err := b.AnswerCallbackQuery(ctx, &telego.AnswerCallbackQueryParams{CallbackQueryID: p.CallbackQueryID, Text: p.Text})
			return err == nil, err
		case "getChat":
			return b.GetChat(ctx, &telego.GetChatParams{ChatID: chat})
		case "deleteMessage":
			err := b.DeleteMessage(ctx, &telego.DeleteMessageParams{ChatID: chat, MessageID: p.MessageID})
			return err == nil, err
		case "getUpdates":
			return b.GetUpdates(ctx, &telego.GetUpdatesParams{Limit: p.Limit, Timeout: p.Timeout})
		default:
			return nil, fmt.Errorf("unsupported Bot API method: %s", request.Method)
		}
	}
	var result any
	times := make([]int64, request.Requests)
	var next atomic.Int64
	var wg sync.WaitGroup
	var failure error
	var failOnce sync.Once
	worker := func() {
		for {
			i := int(next.Add(1)) - 1
			if i >= request.Requests {
				return
			}
			start := time.Now()
			out, err := call()
			times[i] = time.Since(start).Nanoseconds()
			if err != nil {
				failOnce.Do(func() { failure = err })
				return
			}
			if i == 0 {
				result = out
			}
		}
	}
	start := time.Now()
	if request.Concurrency == 1 {
		worker()
	} else {
		for i := 0; i < request.Concurrency; i++ {
			wg.Go(worker)
		}
		wg.Wait()
	}
	elapsed := time.Since(start).Nanoseconds()
	if failure != nil {
		return nil, failure
	}
	return map[string]any{"result": result, "elapsed_ns": elapsed, "latencies_ns": times, "version": "1.14.0"}, nil
}

func main() {
	if len(os.Args) != 2 {
		panic("usage: telego-worker http://127.0.0.1:port")
	}
	u, err := url.Parse(os.Args[1])
	if err != nil || u.Scheme != "http" || u.Hostname() != "127.0.0.1" || u.Port() == "" {
		panic("loopback address required")
	}
	const dummy = "12345:00000000000000000000000000000000000"
	token := os.Getenv("BOT_BENCH_TOKEN")
	if token == "" {
		token = dummy
	}
	if token != dummy {
		panic("benchmark requires the synthetic fixture token")
	}
	bot, err := telego.NewBot(token, telego.WithAPIServer(u.String()))
	if err != nil {
		panic(err)
	}
	input := bufio.NewScanner(os.Stdin)
	input.Buffer(make([]byte, 65536), 2*1024*1024)
	output := json.NewEncoder(os.Stdout)
	for input.Scan() {
		var request batch
		err := json.Unmarshal(input.Bytes(), &request)
		var result map[string]any
		if err == nil {
			result, err = execute(bot, request)
		}
		if err != nil {
			result = map[string]any{"error": err.Error()}
		}
		if err := output.Encode(result); err != nil {
			panic(err)
		}
	}
	if err := input.Err(); err != nil {
		panic(err)
	}
}
