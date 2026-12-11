#include <openssl/evp.h>
#include <algorithm>
#include <array>
#include <chrono>
#include <cstdlib>
#include <iostream>
#include <limits>
#include <memory>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

using Byte = unsigned char;
using Nonce = std::array<Byte, 12>;
using Context = std::unique_ptr<EVP_CIPHER_CTX, decltype(&EVP_CIPHER_CTX_free)>;
const std::array<Byte, 32> key{};
constexpr int tag_size = 16;

void check(bool ok) {
    if (!ok) throw std::runtime_error("AES-256-GCM operation failed");
}

Context setup(bool encrypt) {
    Context ctx(EVP_CIPHER_CTX_new(), EVP_CIPHER_CTX_free);
    check(ctx && EVP_CipherInit_ex(ctx.get(), EVP_aes_256_gcm(), nullptr,
                                   key.data(), nullptr, encrypt) == 1);
    return ctx;
}

bool process(EVP_CIPHER_CTX* ctx, bool encrypt, const Nonce& nonce,
             const Byte* in, int size, Byte* out) {
    int n = 0, final_size = 0;
    check(EVP_CipherInit_ex(ctx, nullptr, nullptr, nullptr, nonce.data(), -1) == 1);
    if (!encrypt) {
        check(EVP_CIPHER_CTX_ctrl(ctx, EVP_CTRL_GCM_SET_TAG, tag_size,
                                 const_cast<Byte*>(in + size)) == 1);
    }
    check(EVP_CipherUpdate(ctx, out, &n, in, size) == 1);
    if (EVP_CipherFinal_ex(ctx, out + n, &final_size) != 1) return false;
    check(n + final_size == size);
    if (encrypt)
        check(EVP_CIPHER_CTX_ctrl(ctx, EVP_CTRL_GCM_GET_TAG, tag_size, out + size) == 1);
    return true;
}

int positive(const std::string& raw) {
    std::size_t end;
    const int n = std::stoi(raw, &end);
    if (n <= 0 || end != raw.size()) throw std::runtime_error("invalid positive integer");
    return n;
}

int env(const char* name, int fallback) {
    const char* raw = std::getenv(name);
    return raw ? positive(raw) : fallback;
}

void set_sequence(Nonce& nonce, unsigned int sequence) {
    nonce[8] = sequence >> 24;
    nonce[9] = sequence >> 16;
    nonce[10] = sequence >> 8;
    nonce[11] = sequence;
}

int main() {
    auto enc = setup(true);
    auto dec = setup(false);
    Nonce nonce{};
    const std::array<Byte, 16> zero{};
    std::array<Byte, 16> opened{};
    std::array<Byte, 32> sealed{};
    constexpr std::array<Byte, 32> known{
        0xce,0xa7,0x40,0x3d,0x4d,0x60,0x6b,0x6e,0x07,0x4e,0xc5,0xd3,0xba,0xf3,0x9d,0x18,
        0xd0,0xd1,0xc8,0xa7,0x99,0x99,0x6b,0xf0,0x26,0x5b,0x98,0xb5,0xd4,0x8a,0xb9,0x19
    };
    check(process(enc.get(), true, nonce, zero.data(), zero.size(), sealed.data()) && sealed == known);
    check(process(dec.get(), false, nonce, sealed.data(), opened.size(), opened.data()) && opened == zero);
    sealed.back() ^= 1;
    check(!process(dec.get(), false, nonce, sealed.data(), opened.size(), opened.data()));

    const auto raw_sizes = std::getenv("BENCH_BYTES");
    std::istringstream sizes(raw_sizes ? raw_sizes : "256,4096,65536");
    const int samples = env("BENCH_SAMPLES", 5);
    bool comma = false;
    unsigned int sequence = 1;
    Byte sink = 0;
    std::cout << "{\"results\":[";
    for (std::string raw; std::getline(sizes, raw, ',');) {
        const int size = positive(raw);
        check(size <= std::numeric_limits<int>::max() - tag_size);
        const int iterations = env("BENCH_ITERS", std::max(32, 1048576 / size));
        std::vector<Byte> input(size, 0x42), encrypted(size + tag_size);
        set_sequence(nonce, 0);
        check(process(enc.get(), true, nonce, input.data(), size, encrypted.data()));
        for (bool fresh : {true, false}) {
            for (bool encrypt : {true, false}) {
                auto run = [&](int times) {
                    for (int i = 0; i < times; ++i) {
                        Context context(nullptr, EVP_CIPHER_CTX_free);
                        if (fresh) context = setup(encrypt);
                        auto* use = fresh ? context.get() : (encrypt ? enc.get() : dec.get());
                        std::unique_ptr<Byte[]> out(new Byte[size + (encrypt ? tag_size : 0)]);
                        set_sequence(nonce, encrypt ? sequence++ : 0);
                        check(process(use, encrypt, nonce,
                                      encrypt ? input.data() : encrypted.data(), size, out.get()));
                        sink ^= out[0];
                    }
                };
                run(std::min(iterations,100));
                std::vector<double> timings;
                for (int s = 0; s < samples; ++s) {
                    const auto start = std::chrono::steady_clock::now();
                    run(iterations);
                    const std::chrono::duration<double, std::nano> elapsed =
                        std::chrono::steady_clock::now() - start;
                    timings.push_back(elapsed.count()/iterations);
                }
                if (comma) std::cout << ',';
                comma = true;
                std::cout << "{\"implementation\":\"cpp_openssl\",\"mode\":\""
                          << (fresh ? "fresh" : "reused") << "\",\"operation\":\""
                          << (encrypt ? "encrypt" : "decrypt") << "\",\"bytes\":"
                          << size << ",\"iterations\":" << iterations << ",\"ns_per_op\":[";
                for (int j = 0; j < samples; ++j) {
                    if (j) std::cout << ',';
                    std::cout << timings[j];
                }
                std::cout << "]}";
            }
        }
    }
    std::cout << "],\"sink\":" << static_cast<int>(sink) << "}\n";
}
