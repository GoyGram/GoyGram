#include <tgbot/Api.h>
#include <tgbot/CurlHttpClient.h>
#include <nlohmann/json.hpp>
#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdlib>
#include <functional>
#include <iostream>
#include <latch>
#include <mutex>
#include <stdexcept>
#include <thread>

using Json = nlohmann::json;
using Clock = std::chrono::steady_clock;
using Updates = std::vector<std::shared_ptr<TgBot::Update>>;
using Result = std::variant<bool, std::shared_ptr<TgBot::User>, std::shared_ptr<TgBot::Message>, Updates>;

static long long ns(Clock::time_point start) {
    return std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - start).count();
}

static std::function<Result()> operation(const TgBot::Api& api, const std::string& name, const Json& params) {
    if (name == "getMe") return [&] { return api.getMe(); };
    if (name == "deleteMessage") {
        const auto chat = params.at("chat_id").get<std::int64_t>();
        const auto message = params.at("message_id").get<std::uint32_t>();
        return [&, chat, message] { return api.deleteMessage(chat, message); };
    }
    if (name == "getUpdates") {
        const auto limit = params.value("limit",100u);
        const auto timeout = params.value("timeout",0u);
        return [&, limit, timeout] { return api.getUpdates(0,limit,timeout); };
    }
    if (name == "sendMessage") {
        TgBot::SendMessageArgs args;
        args.chatId = params.at("chat_id").get<std::int64_t>();
        args.text = params.at("text").get<std::string>();
        args.parseMode = params.value("parse_mode", std::string{});
        if (params.contains("reply_markup")) {
            auto markup = std::make_shared<TgBot::InlineKeyboardMarkup>();
            TgBot::from_json(params.at("reply_markup"), *markup);
            args.replyMarkup = markup;
        }
        return [&, args = std::move(args)] { return api.sendMessage(args); };
    }
    throw std::invalid_argument("unsupported SDK method: " + name);
}

static Json serialize(const Result& result) {
    return std::visit([](const auto& value) -> Json {
        using T = std::decay_t<decltype(value)>;
        if constexpr (std::is_same_v<T,bool>) return value;
        else if constexpr (std::is_same_v<T,Updates>) {
            auto out = Json::array();
            for (const auto& update : value) out.push_back(*update);
            return out;
        } else return *value;
    }, result);
}

static Json batch(const TgBot::Api& api, const Json& request) {
    const auto n = request.at("requests").get<int>();
    const auto c = request.at("concurrency").get<int>();
    if (n <= 0 || c <= 0 || c > 64) throw std::invalid_argument("invalid batch counts");
    auto call = operation(api, request.at("method").get<std::string>(), request.at("params"));
    Result first = false;
    std::vector<long long> latencies(n);
    std::vector<std::thread> workers;
    std::exception_ptr failure;
    std::mutex error_lock;
    std::atomic<int> next = 0;
    std::latch ready(c), start(1), done(c);
    for (int w=0; w<c; ++w) {
        workers.emplace_back([&] {
            auto attempt = [&](auto fn) {
                try { fn(); } catch (...) {
                    std::lock_guard lock(error_lock);
                    if (!failure) failure = std::current_exception();
                }
            };
            ready.count_down();
            start.wait();
            attempt([&] {
                for (int i; (i=next.fetch_add(1,std::memory_order_relaxed)) < n;) {
                    auto t = Clock::now();
                    auto response = call();
                    latencies[i] = ns(t);
                    if (i == 0) first = std::move(response);
                }
            });
            done.count_down();
        });
    }
    ready.wait();
    const auto t = Clock::now();
    start.count_down();
    done.wait();
    const auto elapsed = ns(t);
    for (auto& worker : workers) worker.join();
    if (failure) std::rethrow_exception(failure);
    return {{"result", serialize(first)}, {"version","1.14"}, {"elapsed_ns",elapsed}, {"latencies_ns",latencies}};
}

int main(int argc, char** argv) {
    if (argc != 2 || !std::string_view(argv[1]).starts_with("http://127.0.0.1:")) return 2;
    auto port = std::string_view(argv[1]).substr(sizeof("http://127.0.0.1:") - 1);
    if (port.empty() || port.find_first_not_of("0123456789") != port.npos) return 2;
    setenv("NO_PROXY","127.0.0.1",1);
    setenv("no_proxy","127.0.0.1",1);
    TgBot::CurlHttpClient http;
    TgBot::Api api("12345:local-test-only",http,argv[1]);
    for (std::string line; std::getline(std::cin,line);) {
        try { std::cout << batch(api,Json::parse(line)).dump() << std::endl; }
        catch (const std::exception& e) {
            std::cout << Json({{"error",e.what()}}).dump() << std::endl;
        }
    }
}
