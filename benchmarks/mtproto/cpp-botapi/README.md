# tgbot-cpp Bot API benchmark worker

This harness uses the unmodified public TgBot::Api and SDK-supplied TgBot::CurlHttpClient from tgbot-cpp v1.14 (aa6d3fd2). It accepts only an HTTP loopback base URL and uses a synthetic token. It never calls Telegram. The public calls create SDK request objects, serialize them, send them by libcurl, and parse replies into typed SDK objects. The nlohmann JSON used for the benchmark's stdin/stdout protocol is outside the timed calls. A new worker is used for each measured run, with no warmup requests.

Configure and build the public SDK according to its build instructions, or compile the unchanged client-only source files (the Boost-dependent webhook server is not needed):

    g++ -std=c++20 -O2 -Iinclude -I/path/to/nlohmann/include -c \
      src/{Api,ApiCodec,ApiMethods,CurlHttpClient,HttpClient,InputFile,TgException,Types}.cpp \
      /path/to/worker.cpp
    g++ -O2 -pthread *.o $(pkg-config --libs libcurl) -o worker

Run `./worker http://127.0.0.1:PORT`. It accepts {"method","params","requests","concurrency"} JSON lines and emits one response per line.

For a common fixture, support both HTTP GET and POST (the SDK uses GET if there are no request fields), parse multipart forms, accept protocol defaults omitted from requests (limit=100 and timeout=0 for getUpdates), and keep response assertions to fields in the common SDK contract. In particular v1.14 does not model needs_inline_query_location and has_topic_sidebar.
