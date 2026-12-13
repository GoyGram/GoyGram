using System.Diagnostics;
using System.Reflection;
using System.Security.Cryptography;
using System.Text.Json;
using TL;
using TL.Methods;
using WTelegram;

record Result(long elapsed_ns, int operations, Dictionary<string, int> metrics);

sealed class Peer : Client
{
    readonly Dictionary<long, SortedDictionary<int, byte[]>> uploads;
    readonly Dictionary<long, byte[]> files;
    public readonly Queue<Update> Updates = new();
    public Peer Other;
    public long Id { get; }
    byte[] requestPublic;
    readonly static DateTime Date = DateTimeOffset.FromUnixTimeSeconds(1700000010).UtcDateTime;
    const long Hash = 555001;
    readonly static byte[] TelegramPrime = Convert.FromHexString(
        "c71caeb9c6b1c9048e6c522f70f13f73980d40238e3e21c14934d037563d930f"+
        "48198a0aa7c14058229493d22530f4dbfa336f6e0ac925139543aed44cce7c37"+
        "20fd51f69458705ac68cd4fe6b6b13abdc9746512969328454f18faf8c595f64"+
        "2477fe96bb2a941d5bcd1d4ac8cc49880708fa9b378e3c4f3a9060bee67cf9a4"+
        "a4a695811051907e162753b56b0f6b410dba74d8a84b2a14b3144e0ef1284754"+
        "fd17ed950d5965b4b9dd46582db1178d169c6bc465b0d6ff9ca3928fef5b9ae4"+
        "e418fc15e83ebea0f87fa9ff5eed70050ded2849f47bf959d956850ce929851f"+
        "0d8115f635b105ee2e4e15d04b2454bf6f4fadf034b10403119cd8e3b92fcc5b");

    public Peer(long id, Dictionary<long, SortedDictionary<int, byte[]>> uploads,
        Dictionary<long, byte[]> files) : base(key => key switch
        {
            "api_id" => "12345",
            "api_hash" => "00000000000000000000000000000000",
            _ => null,
        }, new MemoryStream())
    {
        Id = id;
        this.uploads = uploads;
        this.files = files;
        TcpHandler = (_, _) => throw new InvalidOperationException("The fixture must not open sockets");
        var session = typeof(Client).GetField("_dcSession", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(this)!;
        session.GetType().GetField("DataCenter")!.SetValue(session, new DcOption { id = 0 });
    }

    public static void LoadFixtureDh(SecretChats manager)
    {
        using var buffer = new MemoryStream();
        using var writer = new BinaryWriter(buffer);
        writer.Write(0);
        writer.WriteTLObject(new Messages_DhConfig { g = 3, p = TelegramPrime, random = [], version = 13 });
        writer.Write(0);
        buffer.Position = 0;
        manager.Load(buffer);
    }

    public override Task<T> Invoke<T>(IMethod<T> query)
    {
        object response;
        switch (query)
        {
            case Messages_GetDhConfig q:
                var rand = RandomNumberGenerator.GetBytes(256);
                response = q.version == 13 ? new Messages_DhConfigNotModified { random = rand }
                    : (object)new Messages_DhConfig { g = 3, p = TelegramPrime, random = rand, version = 13 };
                break;
            case Messages_RequestEncryption q:
                int id = q.random_id;
                Other.requestPublic = q.g_a;
                Other.Updates.Enqueue(new UpdateEncryption {
                    date = Date, chat = new EncryptedChatRequested { 
                        id = id, access_hash = Hash, date = Date, admin_id = Id, participant_id = Other.Id, g_a = q.g_a,
                    },
                });
                response = new EncryptedChatWaiting { id = id, access_hash = Hash, date = Date, admin_id = Id, participant_id = Other.Id };
                break;
            case Messages_AcceptEncryption q:
                InputEncryptedChat peer = q.peer;
                Other.Updates.Enqueue(new UpdateEncryption {
                    date = Date, chat = new EncryptedChat {
                        id = peer.chat_id, access_hash = Hash, date = Date, admin_id = Other.Id, participant_id = Id,
                        g_a_or_b = q.g_b, key_fingerprint = q.key_fingerprint,
                    },
                });
                response = new EncryptedChat {
                    id = peer.chat_id, access_hash = Hash, date = Date, admin_id = Other.Id, participant_id = Id,
                    g_a_or_b = requestPublic, key_fingerprint = q.key_fingerprint,
                };
                break;
            case Messages_SendEncryptedService q:
                Other.Updates.Enqueue(new UpdateNewEncryptedMessage { message = new EncryptedMessageService {
                    random_id = q.random_id, chat_id = q.peer.chat_id, date = Date, bytes = q.data,
                } });
                response = new Messages_SentEncryptedMessage { date = Date };
                break;
            case Messages_SendEncrypted q:
                Other.Updates.Enqueue(new UpdateNewEncryptedMessage { message = new EncryptedMessage {
                    random_id = q.random_id, chat_id = q.peer.chat_id, date = Date, bytes = q.data,
                } });
                response = new Messages_SentEncryptedMessage { date = Date };
                break;
            case Messages_SendEncryptedFile q:
                var (fid, partCount, fingerprint) = q.file switch
                {
                    InputEncryptedFileUploaded f => (f.id, f.parts, f.key_fingerprint),
                    InputEncryptedFileBigUploaded f => (f.id, f.parts, f.key_fingerprint),
                    _ => throw new InvalidOperationException("Expected uploaded fixture file"),
                };
                var parts = uploads[fid].Values;
                Check.That(parts.Count == partCount, "File part count");
                var encrypted = parts.SelectMany(bytes => bytes).ToArray();
                files.Add(fid, encrypted);
                uploads.Remove(fid);
                var file = new EncryptedFile { id = fid, access_hash = Hash, dc_id = 0, size = encrypted.Length,
                    key_fingerprint = fingerprint };
                Other.Updates.Enqueue(new UpdateNewEncryptedMessage { message = new EncryptedMessage {
                    random_id = q.random_id, chat_id = q.peer.chat_id, date = Date, bytes = q.data, file = file,
                } });
                response = new Messages_SentEncryptedFile { date = Date, file = file };
                break;
            case Upload_SaveFilePart q:
                SavePart(q.file_id, q.file_part, q.bytes);
                response = true;
                break;
            case Upload_SaveBigFilePart q:
                SavePart(q.file_id, q.file_part, q.bytes);
                response = true;
                break;
            case Upload_GetFile q:
                var location = (InputEncryptedFileLocation)q.location;
                var data = files[location.id];
                int start = checked((int)q.offset);
                int end = Math.Min(data.Length, start + q.limit);
                response = new Upload_File { bytes = data[start..end] };
                break;
            case Messages_ReadEncryptedHistory q:
                Other.Updates.Enqueue(new UpdateEncryptedMessagesRead { chat_id = q.peer.chat_id, max_date = q.max_date, date = Date });
                response = true;
                break;
            default: throw new InvalidOperationException("Unexpected fixture request: " + query.GetType());
        }
        return Task.FromResult((T)response);
    }

    void SavePart(long fileId, int part, byte[] bytes)
    {
        if (!uploads.TryGetValue(fileId, out var set))
            uploads[fileId] = set = new SortedDictionary<int, byte[]>();
        set.Add(part, bytes);
    }
}

static class Check
{
    public static void That(bool valid, string why)
    {
        if (!valid) throw new InvalidOperationException(why);
    }
}

static class Program
{
    static long NewId() => BitConverter.ToInt64(RandomNumberGenerator.GetBytes(8));
    static long Clock() => Stopwatch.GetTimestamp();
    static long Ns(long ticks) => (long)(ticks * (1_000_000_000.0 / Stopwatch.Frequency));
    static readonly string[] Cases = ["secret-file-memory-65549b", "secret-ttl-read-delete"];
    static async Task<Result> Run(string which, int iterations)
    {
        long ticks = 0;
        byte[] raw = which.StartsWith("secret-file") ? RandomNumberGenerator.GetBytes(65549) : null;
        var hash = raw is null ? null : SHA256.HashData(raw);
        for (int i = 0; i < iterations; i++)
        {
            var uploads = new Dictionary<long, SortedDictionary<int, byte[]>>();
            var files = new Dictionary<long, byte[]>();
            using var alice = new Peer(101, uploads, files);
            using var bob = new Peer(202, uploads, files);
            alice.Other = bob;
            bob.Other = alice;
            using var a = new SecretChats(alice);
            using var b = new SecretChats(bob);
            Peer.LoadFixtureDh(a);
            Peer.LoadFixtureDh(b);
            var id = await a.Request(new InputUser(202, 777));
            Check.That(await b.HandleUpdate((UpdateEncryption)bob.Updates.Dequeue(), true), "Bob accepted");
            Check.That(await a.HandleUpdate((UpdateEncryption)alice.Updates.Dequeue()), "Alice established");
            while (alice.Updates.TryDequeue(out var aNotify))
                a.DecryptMessage(((UpdateNewEncryptedMessage)aNotify).message);
            while (bob.Updates.TryDequeue(out var bNotify))
                b.DecryptMessage(((UpdateNewEncryptedMessage)bNotify).message);
            Check.That(a.IsChatActive(id) && b.IsChatActive(id), "Ready chat");
            if (raw is not null)
            {
                using var buffer = new MemoryStream(raw, false);
                using var downloaded = new MemoryStream();
                var document = new TL.Layer143.DecryptedMessageMediaDocument {
                    thumb = [], mime_type = "application/octet-stream", caption = "local file", attributes = [
                        new DocumentAttributeFilename { file_name = "payload.bin" },
                    ],
                };
                var sent = new TL.Layer73.DecryptedMessage {
                    flags = TL.Layer73.DecryptedMessage.Flags.has_media, random_id = NewId(), message = "", media = document,
                };
                var started = Clock();
                var file = await a.UploadFile(buffer, document);
                await a.SendMessage(id, sent, file: file);
                var relay = (EncryptedMessage)((UpdateNewEncryptedMessage)bob.Updates.Dequeue()).message;
                var recv = (TL.Layer73.DecryptedMessage)b.DecryptMessage(relay).Single();
                var media = (TL.Layer143.DecryptedMessageMediaDocument)recv.media;
                Check.That(recv.RandomId == sent.RandomId && media.size == raw.Length && media.caption == "local file", "Received document metadata");
                var cipher = files[((EncryptedFile)relay.file).id];
                Check.That(cipher.Length == ((raw.Length + 15) & ~15) && !cipher.AsSpan(0, 64).SequenceEqual(raw.AsSpan(0, 64)), "Ciphertext shape");
                await b.DownloadFile((EncryptedFile)relay.file, media, downloaded);
                Check.That(downloaded.ToArray() is var output && output.Length == raw.Length && SHA256.HashData(output).SequenceEqual(hash), "Downloaded plaintext hash");
                ticks += Clock() - started;
            }
            else
            {
                var sent = new TL.Layer73.DecryptedMessage { random_id = NewId(), message = "read and remove" };
                await a.SendMessage(id, sent);
                var delivered = b.DecryptMessage(((UpdateNewEncryptedMessage)bob.Updates.Dequeue()).message).Single();
                Check.That(delivered.RandomId == sent.RandomId, "Control target delivered");
                var recipientTtl = new Dictionary<int, int>();
                var started = Clock();
                Task<Messages_SentEncryptedMessage> Send(DecryptedMessageAction action) =>
                    b.SendMessage(id, new TL.Layer23.DecryptedMessageService { random_id = NewId(), action = action });
                await Send(new TL.Layer8.DecryptedMessageActionSetMessageTTL { ttl_seconds = 30 });
                var date = DateTimeOffset.FromUnixTimeSeconds(1700000010).UtcDateTime;
                await bob.Messages_ReadEncryptedHistory(b.Chats.Single().Peer, date);
                await Send(new TL.Layer8.DecryptedMessageActionReadMessages { random_ids = [sent.RandomId] });
                await Send(new TL.Layer8.DecryptedMessageActionDeleteMessages { random_ids = [sent.RandomId] });
                DecryptedMessageAction Receive() => a.DecryptMessage(((UpdateNewEncryptedMessage)alice.Updates.Dequeue()).message).Single().Action;
                var ttl = (TL.Layer8.DecryptedMessageActionSetMessageTTL)Receive();
                recipientTtl[id] = ttl.ttl_seconds;
                Check.That(recipientTtl[id] == 30, "Recipient TTL");
                var read = (UpdateEncryptedMessagesRead)alice.Updates.Dequeue();
                Check.That(read.chat_id == id && read.max_date == date, "Read date");
                Check.That(Receive() is TL.Layer8.DecryptedMessageActionReadMessages markRead &&
                    markRead.random_ids.SequenceEqual(new[] {sent.RandomId}), "Read IDs");
                Check.That(Receive() is TL.Layer8.DecryptedMessageActionDeleteMessages delete &&
                    delete.random_ids.SequenceEqual(new[] {sent.RandomId}), "Deleted IDs");
                Check.That(alice.Updates.Count == 0, "One delivery per operation");
                ticks += Clock() - started;
            }
        }
        return new Result(Ns(ticks), iterations, raw is null ? [] : new() { ["verified_bytes"] = checked(raw.Length * iterations) });
    }
    public static async Task Main(string[] args)
    {
        Helpers.Log = (_, value) => Console.Error.WriteLine(value);
        if (args.SequenceEqual(new[] {"LIST"}))
        {
            Console.WriteLine(JsonSerializer.Serialize(Cases));
            return;
        }
        Check.That(args.Length == 2 && Cases.Contains(args[0]) && int.TryParse(args[1], out var _) && int.Parse(args[1]) > 0, "Usage: LIST | CASE ITERATIONS");
        Console.WriteLine(JsonSerializer.Serialize(await Run(args[0], int.Parse(args[1]))));
    }
}
