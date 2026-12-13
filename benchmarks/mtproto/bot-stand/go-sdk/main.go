package main

import (
	"bufio"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/url"
	"os"
	"strconv"
	"sync"
	"sync/atomic"
	"time"

	botapi "github.com/go-telegram-bot-api/telegram-bot-api/v5"
	"gopkg.in/telebot.v4"
)

type batch struct {
	Method      string          `json:"method"`
	Params      json.RawMessage `json:"params"`
	Requests    int             `json:"requests"`
	Concurrency int             `json:"concurrency"`
}

type params[T any] struct {
	ChatID     int64  `json:"chat_id"`
	MessageID  int    `json:"message_id"`
	CallbackID string `json:"callback_query_id"`
	Text       string `json:"text"`
	ParseMode  string `json:"parse_mode"`
	Markup     *T     `json:"reply_markup"`
	Limit      int    `json:"limit"`
	Timeout    int    `json:"timeout"`
}

type prepare func(batch) (func() (any, error), error)

func makeBotAPI(base, token string) prepare {
	bot := &botapi.BotAPI{Token: token, Client: &http.Client{}}
	bot.SetAPIEndpoint(base + "/bot%s/%s")
	return func(b batch) (func() (any, error), error) {
		var p params[botapi.InlineKeyboardMarkup]
		if err := json.Unmarshal(b.Params, &p); err != nil {
			return nil, err
		}
		return func() (any, error) {
			switch b.Method {
			case "getMe":
				return bot.GetMe()
			case "sendMessage":
				cfg := botapi.NewMessage(p.ChatID, p.Text)
				cfg.ParseMode = p.ParseMode
				if p.Markup != nil {
					cfg.ReplyMarkup = p.Markup
				}
				return bot.Send(cfg)
			case "editMessageReplyMarkup":
				if p.Markup == nil {
					return nil, errors.New("missing markup")
				}
				return bot.Send(botapi.NewEditMessageReplyMarkup(p.ChatID, p.MessageID, *p.Markup))
			case "answerCallbackQuery":
				return apiResultBool(bot.Request(botapi.NewCallback(p.CallbackID, p.Text)))
			case "deleteMessage":
				return apiResultBool(bot.Request(botapi.NewDeleteMessage(p.ChatID, p.MessageID)))
			case "getChat":
				return bot.GetChat(botapi.ChatInfoConfig{ChatConfig: botapi.ChatConfig{ChatID: p.ChatID}})
			case "getUpdates":
				return bot.GetUpdates(botapi.UpdateConfig{Limit: p.Limit, Timeout: p.Timeout})
			default:
				return nil, fmt.Errorf("unsupported method %s", b.Method)
			}
		}, nil
	}
}

func apiResultBool(reply *botapi.APIResponse, err error) (any, error) {
	if err != nil {
		return nil, err
	}
	var value bool
	err = json.Unmarshal(reply.Result, &value)
	return value, err
}

func teleResult[T any](response []byte, err error) (any, error) {
	if err != nil {
		return nil, err
	}
	var envelope struct{ Result T }
	err = json.Unmarshal(response, &envelope)
	return envelope.Result, err
}

func makeTelebot(base, token string) (prepare, error) {
	bot, err := telebot.NewBot(telebot.Settings{URL: base, Token: token, Offline: true})
	if err != nil {
		return nil, err
	}
	return func(b batch) (func() (any, error), error) {
		var p params[telebot.ReplyMarkup]
		if err := json.Unmarshal(b.Params, &p); err != nil {
			return nil, err
		}
		return func() (any, error) {
			chat := &telebot.Chat{ID: p.ChatID}
			switch b.Method {
			case "getMe":
				return teleResult[telebot.User](bot.Raw("getMe", nil))
			case "sendMessage":
				return bot.Send(chat, p.Text, &telebot.SendOptions{ParseMode: telebot.ParseMode(p.ParseMode), ReplyMarkup: p.Markup})
			case "editMessageReplyMarkup":
				if p.Markup == nil {
					return nil, errors.New("missing markup")
				}
				return bot.EditReplyMarkup(&telebot.Message{ID: p.MessageID, Chat: chat}, p.Markup)
			case "answerCallbackQuery":
				return teleResult[bool](bot.Raw("answerCallbackQuery", &telebot.CallbackResponse{CallbackID: p.CallbackID, Text: p.Text}))
			case "deleteMessage":
				return teleResult[bool](bot.Raw("deleteMessage", map[string]string{
					"chat_id": strconv.FormatInt(p.ChatID, 10), "message_id": strconv.Itoa(p.MessageID),
				}))
			case "getChat":
				return bot.ChatByID(p.ChatID)
			case "getUpdates":
				return teleResult[[]telebot.Update](bot.Raw("getUpdates", map[string]string{"limit": strconv.Itoa(p.Limit), "timeout": strconv.Itoa(p.Timeout)}))
			default:
				return nil, fmt.Errorf("unsupported method %s", b.Method)
			}
		}, nil
	}, nil
}

func execute(adapter prepare, name string, b batch) (map[string]any, error) {
	if b.Requests <= 0 || b.Concurrency <= 0 {
		return nil, errors.New("invalid batch size")
	}
	call, err := adapter(b)
	if err != nil {
		return nil, err
	}
	timings := make([]int64, b.Requests)
	var result any
	var next atomic.Int64
	var failure error
	var firstError sync.Once
	worker := func() {
		for {
			i := int(next.Add(1)) - 1
			if i >= b.Requests {
				return
			}
			t := time.Now()
			value, callErr := call()
			timings[i] = time.Since(t).Nanoseconds()
			if callErr != nil {
				firstError.Do(func() { failure = callErr })
				return
			}
			if i == 0 {
				result = value
			}
		}
	}
	start := time.Now()
	if b.Concurrency == 1 {
		worker()
	} else {
		var workers sync.WaitGroup
		for i := 0; i < b.Concurrency; i++ {
			workers.Go(worker)
		}
		workers.Wait()
	}
	elapsed := time.Since(start).Nanoseconds()
	if failure != nil {
		return nil, failure
	}
	version := map[string]string{"telegram-bot-api": "5.5.1", "telebot": "4.0.1"}[name]
	return map[string]any{"result": result, "elapsed_ns": elapsed, "latencies_ns": timings, "version": version}, nil
}

func main() {
	if len(os.Args) != 3 {
		panic("usage: go-sdk telegram-bot-api|telebot http://127.0.0.1:port")
	}
	name := os.Args[1]
	base, err := url.Parse(os.Args[2])
	if err != nil || base.Scheme != "http" || base.Hostname() != "127.0.0.1" || base.Port() == "" || base.User != nil || base.Path != "" || base.RawQuery != "" || base.Fragment != "" {
		panic("loopback address required")
	}
	token := os.Getenv("BOT_BENCH_TOKEN")
	if token != "12345:local-test-only" && token != "12345:00000000000000000000000000000000000" {
		panic("benchmark requires a synthetic fixture token")
	}

	var adapter prepare
	switch name {
	case "telegram-bot-api":
		adapter = makeBotAPI(base.String(), token)
	case "telebot":
		adapter, err = makeTelebot(base.String(), token)
		if err != nil {
			panic(err)
		}
	default:
		panic("unknown SDK")
	}

	input := bufio.NewScanner(os.Stdin)
	input.Buffer(make([]byte, 65_536), 2*1024*1024)
	output := json.NewEncoder(os.Stdout)
	for input.Scan() {
		var b batch
		readErr := json.Unmarshal(input.Bytes(), &b)
		var result map[string]any
		if readErr == nil {
			result, readErr = execute(adapter, name, b)
		}
		if readErr != nil {
			result = map[string]any{"error": readErr.Error()}
		}
		if err := output.Encode(result); err != nil {
			panic(err)
		}
	}
	if err := input.Err(); err != nil {
		panic(err)
	}
}
