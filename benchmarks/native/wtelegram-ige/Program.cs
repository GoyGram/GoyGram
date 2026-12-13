using System.Diagnostics;
using System.Security.Cryptography;
using System.Text.Json;
using WTelegram;

const int iterations = 2000;
const int rounds = 7;
byte[] key = Enumerable.Range(0, 32).Select(value => (byte)value).ToArray();
byte[] iv = Enumerable.Range(32, 32).Select(value => (byte)value).ToArray();
List<object> rows = [];

foreach (int size in new[] { 256, 4096, 65536 })
{
    byte[] plain = Enumerable.Range(0, size).Select(value => (byte)value).ToArray();
    (double[] encrypt, byte[] cipher) = Measure(plain, true);
    (double[] decrypt, byte[] decoded) = Measure(cipher, false);
    if (!decoded.AsSpan().SequenceEqual(plain))
        throw new InvalidOperationException("WTelegram AES-IGE round trip failed.");
    string hash = Convert.ToHexStringLower(SHA256.HashData(cipher));
    Add("encrypt", encrypt);
    Add("decrypt", decrypt);

    void Add(string operation, double[] samples) => rows.Add(new
    {
        implementation = "WTelegramClient / fresh context",
        language = "C#",
        version = "4.4.13",
        operation,
        bytes = size,
        iterations,
        ciphertext_sha256 = hash,
        ns_per_op = samples,
        median_ns = samples.Order().ElementAt(rounds / 2),
    });
}

Console.WriteLine(JsonSerializer.Serialize(rows));

(double[], byte[]) Measure(byte[] input, bool encrypt)
{
    double[] samples = new double[rounds];
    byte[] result = [];
    for (int round = 0; round < rounds; round++)
    {
        long start = Stopwatch.GetTimestamp();
        for (int index = 0; index < iterations; index++)
            result = Encryption.AES_IGE_EncryptDecrypt(input, key, iv, encrypt);
        samples[round] = Stopwatch.GetElapsedTime(start).TotalNanoseconds / iterations;
    }
    return (samples, result);
}
