# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations
import asyncio, hashlib, inspect, json, os, secrets, struct, tempfile, time, urllib.parse, logging
from contextlib import suppress
from hashlib import sha1, sha256
from pathlib import Path
from collections.abc import Sequence
from typing import Any, Literal, Protocol, TYPE_CHECKING, TypedDict, cast
from goygram.errors import ChannelNotFoundError, ConnectionClosedError, FileReferenceExpiredError, FloodWaitError, GoyGramError, RPCError
from goygram.api.types import mtname
from goygram.core.bus import Bus
import re as _re

log = logging.getLogger("goygram.mtproto")
_RPC_TIMEOUT = 30.0


def _expire_rpc(future: asyncio.Future[dict[str, Any]]) -> None:
    if not future.done():
        future.set_exception(TimeoutError())


def _inline_dc(obj: Any) -> int | None:
    if isinstance(obj, dict):
        obj = cast(dict[str, Any], obj)
        if isinstance(obj.get("dc_id"), int) and "InlineMessageID" in str(obj.get("_") or ""):
            return int(obj["dc_id"])
        for value in obj.values():
            if not isinstance(value, (dict, list, tuple)):
                continue
            found = _inline_dc(value)
            if found is not None:
                return found
    elif isinstance(obj, (list, tuple)):
        for value in cast(Sequence[object], obj):
            if not isinstance(value, (dict, list, tuple)):
                continue
            found = _inline_dc(value)
            if found is not None:
                return found
    return None


_INPUT_PEER_CHANNEL = 0x27BCBBFC


def _peer_channel_id(peer: Any) -> int | None:
    if isinstance(peer, int) and peer < -1000000000000:
        return peer
    if isinstance(peer, (bytes, bytearray, memoryview)):
        raw = bytes(cast(Sequence[int], peer))
        if len(raw) >= 12 and int.from_bytes(raw[:4], "little") == _INPUT_PEER_CHANNEL:
            return -1000000000000 - int.from_bytes(raw[4:12], "little", signed=True)
    return None


def _parse_migrate(exc: BaseException) -> tuple[str, int] | None:
    text = str(exc).upper()
    match = _re.search(r"(USER|PHONE|NETWORK)_MIGRATE_(\d+)", text)
    if match:
        return ("home", int(match.group(2)))
    match = _re.search(r"(FILE|STATS)_MIGRATE_(\d+)", text)
    if match:
        return ("export", int(match.group(2)))
    return None

from goygram.protocol.tl_core import IntermediateTransport, MTCodec, MTMessage, MsgIdGen, Reader, build_msg_container, factorize, kdf, rsa_pad_encrypt

try:
    from goygram import ext as rx
except Exception:
    rx = None


class _Rx(Protocol):
    def serialize_method(self, method: str, args: dict[str, Any]) -> bytes: ...
    def serialize_constructor(self, name: str, args: dict[str, Any]) -> bytes: ...
    def deserialize_constructor(self, data: bytes) -> dict[str, Any] | list[object]: ...
    def aes_ige_enc(self, data: bytes, key: bytes, iv: bytes) -> bytes: ...
    def aes_ige_dec(self, data: bytes, key: bytes, iv: bytes) -> bytes: ...
    def mtproto_seal(self, auth: bytes, auth_key_id: bytes, salt: bytes, session_id: bytes, msg_id: int, seq: int, body: bytes, padding: bytes) -> bytes: ...
    def mtproto_seal_rpc(self, auth: bytes, auth_key_id: bytes, salt: bytes, session_id: bytes, msg_id: int, seq: int, method: str, args: dict[str, Any], random_padding: bytes) -> bytes: ...
    def mtproto_open(self, packet: bytes, auth: bytes, auth_key_id: bytes, session_id: bytes) -> tuple[int, int, bytes]: ...
    def mtproto_open_frames(self, data: bytes, auth: bytes, auth_key_id: bytes, session_id: bytes) -> tuple[int, list[tuple[int, int, int | None, bool, bytes]], int]: ...


class _PendingContainer(TypedDict):
    type: Literal["container"]
    msg_ids: list[int]


if TYPE_CHECKING:
    _RpcFuture = asyncio.Future[dict[str, Any]]
    _PendingRequest = tuple[_RpcFuture, dict[str, Any]] | tuple[_RpcFuture, dict[str, Any], int | str | None, str | None]
    _PendingEntry = _PendingRequest | _PendingContainer
    _Cursor = dict[str, int | dict[int, int]]
else:
    _RpcFuture = object
    _PendingRequest = object
    _PendingEntry = object
    _Cursor = object


def _require_rx() -> _Rx:
    if rx is None:
        raise RuntimeError('rx (goygram.ext) is not available')
    return cast(_Rx, rx)

TELEGRAM_RSA_KEYS: dict[int, int] = {
    847625836280919973: int("22081946531037833540524260580660774032207476521197121128740358761486364763467087828766873972338019078976854986531076484772771735399701424566177039926855356719497736439289455286277202113900509554266057302466528985253648318314129246825219640197356165626774276930672688973278712614800066037531599375044750753580126415613086372604312320014358994394131667022861767539879232149461579922316489532682165746762569651763794500923643656753278887871955676253526661694459370047843286685859688756429293184148202379356802488805862746046071921830921840273062124571073336369210703400985851431491295910187179045081526826572515473914151"),
    1562291298945373506: int("23978758553106631992002580305620005835060400692492410830911253690968985161770919571023213268734637655796435779238577529598157303153929847488434262037216243092374262144086701552588446162198373312512977891135864544907383666560742498178155572733831904785232310227644261688873841336264291123806158164086416723396618993440700301670694812377102225720438542027067699276781356881649272759102712053106917756470596037969358935162126553921536961079884698448464480018715128825516337818216719699963463996161433765618041475321701550049005950467552064133935768219696743607832667385715968297285043180567281391541729832333512747963903"),
    -5859577972006586033: int("22718646979021445086805300267873836551952264292680929983215333222894263271262525404635917732844879510479026727119219632282263022986926715926905675829369119276087034208478103497496557160062032769614235480480336458978483235018994623019124956728706285653879392359295937777480998285327855536342942377483433941973435757959758939732133845114873967169906896837881767555178893700532356888631557478214225236142802178882405660867509208028117895779092487773043163348085906022471454630364430126878252139917614178636934412103623869072904053827933244809215364242885476208852061471203189128281292392955960922615335169478055469443233"),
    6491968696586960280: int("24037766801008650742980770419085067708599000106468359115503808361335510549334399420739246345211161442047800836519033544747025851693968269285475039555231773313724462564908666239840898204833183290939296455776367417572678362602041185421910456164281750840651140599266716366431221860463163678044675384797103831824697137394559208723253047225996994374103488753637228569081911062604259973219466527532055001206549020539767836549715548081391829906556645384762696840019083743214331245456023666332360278739093925808884746079174665122518196162846505196334513910135812480878181576802670132412681595747104670774040613733524133809153"),
    -4344800451088585951: int("24403446649145068056824081744112065346446136066297307473868293895086332508101251964919587745984311372853053253457835208829824428441874946556659953519213382748319518214765985662663680818277989736779506318868003755216402538945900388706898101286548187286716959100102939636333452457308619454821845196109544157601096359148241435922125602449263164512290854366930013825808102403072317738266383237191313714482187326643144603633877219028262697593882410403273959074350849923041765639673335775605842311578109726403165298875058941765362622936097839775380070572921007586266115476975819175319995527916042178582540628652481530373407"),
    -7306692244673891685: int("25081407810410225030931722734886059247598515157516470397242545867550116598436968553551465554653745201634977779380884774534457386795922003815072071558370597290368737862981871277312823942822144802509055492512145589734772907225259038113414940384446493111736999668652848440655603157665903721517224934142301456312994547591626081517162758808439979745328030376796953660042629868902013177751703385501412640560275067171555763725421377065095231095517201241069856888933358280729674273422117201596511978645878544308102076746465468955910659145532699238576978901011112475698963666091510778777356966351191806495199073754705289253783"),
    -5738946642031285640: int("22347337644621997830323797217583448833849627595286505527328214795712874535417149457567295215523199212899872122674023936713124024124676488204889357563104452250187725437815819680799441376434162907889288526863223004380906766451781702435861040049293189979755757428366240570457372226323943522935844086838355728767565415115131238950994049041950699006558441163206523696546297006014416576123345545601004508537089192869558480948139679182328810531942418921113328804749485349441503927570568778905918696883174575510385552845625481490900659718413892216221539684717773483326240872061786759868040623935592404144262688161923519030977"),
    8205599988028290019: int("24573455207957565047870011785254215390918912369814947541785386299516827003508659346069416840622922416779652050319196701077275060353178142796963682024347858398319926119639265555410256455471016400261630917813337515247954638555325280392998950756512879748873422896798579889820248358636937659872379948616822902110696986481638776226860777480684653756042166610633513404129518040549077551227082262066602286208338952016035637334787564972991208252928951876463555456715923743181359826124083963758009484867346318483872552977652588089928761806897223231500970500186019991032176060579816348322451864584743414550721639495547636008351"),
}


def _btoi(b:bytes)->int:
    return int.from_bytes(b, "big")


def _itob(i:int)->bytes:
    return i.to_bytes(256, "big")


_DH_G_QUADRATIC: dict[int, tuple[int, tuple[int, ...]]] = {2: (8, (7,)), 3: (3, (2,)), 5: (5, (1, 4)), 6: (24, (19, 23)), 7: (7, (3, 5, 6))}
_DH_SAFETY_MARGIN = 2 ** (2048 - 64)


def _is_prime(n:int, rounds:int=15)->bool:
    if n < 2: return False
    for small in (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37):
        if n % small == 0: return n == small
    d = n - 1; s = 0
    while d % 2 == 0: d //= 2; s += 1
    witnesses = [2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37]
    witnesses += [secrets.randbelow(n - 3) + 2 for _ in range(rounds)]
    for witness in witnesses:
        x = pow(witness, d, n)
        if x in (1, n - 1): continue
        for _ in range(s - 1):
            x = x * x % n
            if x == n - 1: break
        else:
            return False
    return True


def _check_dh_prime(dh_prime:int)->None:
    if not 2 ** 2047 < dh_prime < 2 ** 2048: raise RuntimeError('dh_prime is not a 2048-bit number')
    if not _is_prime(dh_prime): raise RuntimeError('dh_prime is not prime')
    if not _is_prime((dh_prime - 1) // 2): raise RuntimeError('dh_prime is not a safe prime')


def _check_dh_g(dh_prime:int, g:int)->None:
    if g not in (2, 3, 4, 5, 6, 7): raise RuntimeError(f'dh g out of range: {g}')
    rule = _DH_G_QUADRATIC.get(g)
    if rule is not None and dh_prime % rule[0] not in rule[1]: raise RuntimeError(f'dh g={g} is not a quadratic residue mod dh_prime')


def _check_dh_g_a(dh_prime:int, g_a:int)->None:
    if not 1 < g_a < dh_prime - 1: raise RuntimeError('g_a is not within (1, dh_prime - 1)')
    if not _DH_SAFETY_MARGIN <= g_a <= dh_prime - _DH_SAFETY_MARGIN: raise RuntimeError('g_a is outside the recommended safety range')
    if pow(g_a, (dh_prime - 1) // 2, dh_prime) not in (1, dh_prime - 1): raise RuntimeError('g_a fails the subgroup check')


def _new_nonce_hash(new_nonce:bytes, auth_key:bytes, number:int)->bytes:
    return sha1(new_nonce + bytes([number]) + sha1(auth_key).digest()[:8]).digest()[4:20]


def _xor(a:bytes, b:bytes)->bytes:
    return bytes(i ^ j for i, j in zip(a, b))


def _compute_password_hash(algo:dict[str,Any], password:str)->bytes:
    salt1 = bytes(algo["salt1"])
    salt2 = bytes(algo["salt2"])
    hash1 = sha256(salt1 + password.encode() + salt1).digest()
    hash2 = sha256(salt2 + hash1 + salt2).digest()
    hash3 = hashlib.pbkdf2_hmac("sha512", hash2, salt1, 100000)
    return sha256(salt2 + hash3 + salt2).digest()


def _compute_password_check(state:dict[str,Any], password:str)->tuple[int,bytes,bytes]:
    algo = dict(state["current_algo"])
    p_bytes = bytes(algo["p"])
    p = _btoi(p_bytes)
    g = int(algo["g"])
    g_bytes = _itob(g)
    b_bytes = bytes(state["srp_B"])
    b = _btoi(b_bytes)
    srp_id = int(state["srp_id"])
    x_bytes = _compute_password_hash(algo, password)
    x = _btoi(x_bytes)
    g_x = pow(g, x, p)
    k = _btoi(sha256(p_bytes + g_bytes).digest())
    kg_x = (k * g_x) % p
    while True:
        a_bytes = secrets.token_bytes(256)
        a = _btoi(a_bytes)
        a_pub = pow(g, a, p)
        a_pub_bytes = _itob(a_pub)
        u = _btoi(sha256(a_pub_bytes + b_bytes).digest())
        if u > 0:
            break
    g_b = (b - kg_x) % p
    s = pow(g_b, a + (u * x), p)
    k_bytes = sha256(_itob(s)).digest()
    m1_bytes = sha256(
        _xor(sha256(p_bytes).digest(), sha256(g_bytes).digest())
        + sha256(bytes(algo["salt1"])).digest()
        + sha256(bytes(algo["salt2"])).digest()
        + a_pub_bytes
        + b_bytes
        + k_bytes
    ).digest()
    return srp_id, a_pub_bytes, m1_bytes


def _tl_bytes_at(b:bytes, p:int)->tuple[bytes,int]:
    n0 = b[p]
    p += 1
    if n0 == 254:
        n = int.from_bytes(b[p:p+3], "little")
        p += 3
        head = 4
    else:
        n = n0
        head = 1
    d = b[p:p+n]
    p += n
    pad = (4 - ((head + n) % 4)) % 4
    p += pad
    return d, p


def _skip_tl_object(b:bytes, p:int)->int:
    if p + 4 > len(b):
        return len(b)
    cid = int.from_bytes(b[p:p+4], "little")
    p += 4
    if cid == 0x1cb5c415:
        if p + 4 > len(b):
            return len(b)
        cnt = int.from_bytes(b[p:p+4], "little", signed=True)
        p += 4
        for _ in range(max(cnt, 0)):
            p = _skip_tl_object(b, p)
        return p
    if cid in {0x997275b5, 0xbc799737}:
        return p
    if cid == 0x2144ca19:
        p += 4
        _, p = _tl_bytes_at(b, p)
        return p
    if cid in {0x31774388, 0xd3bc4b7a, 0x44747e9a}:
        flags = int.from_bytes(b[p:p+4], "little", signed=True); p += 4
        p += 8
        _, p = _tl_bytes_at(b, p)
        _, p = _tl_bytes_at(b, p)
        if flags & (1 << 1):
            _, p = _tl_bytes_at(b, p)
        if flags & (1 << 4):
            _, p = _tl_bytes_at(b, p)
        _, p = _tl_bytes_at(b, p)
        if flags & (1 << 0):
            p += 4
        _, p = _tl_bytes_at(b, p)
        _, p = _tl_bytes_at(b, p)
        _, p = _tl_bytes_at(b, p)
        p += 4
        if flags & (1 << 2):
            p += 4
        if flags & (1 << 3):
            p += 4
        if flags & (1 << 5):
            p += 4
        if flags & (1 << 6):
            p += 4
        return p
    return len(b)


def _parse_user_obj(b:bytes)->dict[str,Any]|None:
    if len(b) < 12:
        return None
    cid = int.from_bytes(b[:4], "little")

    if cid in {0x020b1422, 0xb1b8cc83, 0x8f97c628, 0x5c0d0a2a, 0xd8576e2a, 0x7fe4ab4, 0x2e13f2c3, 0xebe8e785, 0x31774388, 0xd3bc4b7a}:
        return _parse_user_obj_v4(b, cid)
    log.warning("Unsupported user constructor 0x%08x, raw_length=%s", cid, len(b))
    return None


def _parse_user_obj_v4(b:bytes, cid:int)->dict[str,Any]|None:
    def _try_parse(with_flags2:bool)->dict[str,Any]|None:
        try:
            p = 4
            if with_flags2:
                flags = int.from_bytes(b[p:p+4], "little", signed=True); p += 4
                _flags2 = int.from_bytes(b[p:p+4], "little", signed=True); p += 4
            else:
                flags = int.from_bytes(b[p:p+4], "little", signed=True); p += 4
            user_id = int.from_bytes(b[p:p+8], "little", signed=False); p += 8
            if user_id == 0 or user_id > 10**12:
                return None
            access_hash = None
            if flags & (1 << 0):
                access_hash = int.from_bytes(b[p:p+8], "little", signed=True); p += 8
            first_name = None
            if flags & (1 << 1):
                raw, p = _tl_bytes_at(b, p)
                first_name = raw.decode("utf-8", errors="ignore")
            last_name = None
            if flags & (1 << 2):
                raw, p = _tl_bytes_at(b, p)
                last_name = raw.decode("utf-8", errors="ignore")
            username = None
            if flags & (1 << 3) or flags & (1 << 6):
                raw, p = _tl_bytes_at(b, p)
                username = raw.decode("utf-8", errors="ignore")
            phone = None
            if flags & (1 << 4):
                raw, p = _tl_bytes_at(b, p)
                phone = raw.decode("utf-8", errors="ignore")
            out: dict[str, Any] = {"id": user_id}
            if access_hash is not None:
                out["access_hash"] = access_hash
            if first_name:
                out["first_name"] = first_name
            if last_name:
                out["last_name"] = last_name
            if username:
                out["username"] = username
            if phone:
                out["phone"] = phone
            return out
        except Exception:
            return None
    try:
        result = _try_parse(True)
        if result is None:
            result = _try_parse(False)
        if result is None:
            log.warning("User parse: both modes failed for cid=0x%08x, raw_length=%s", cid, len(b))
        return result
    except Exception:
        log.warning("User parse exception for cid=0x%08x, raw_length=%s", cid, len(b))
        return None

class ProxyCfg:
    def __init__(self, scheme:str, host:str, port:int, user:str|None=None, pwd:str|None=None)->None:
        self.scheme, self.host, self.port, self.user, self.pwd = scheme, host, port, user, pwd

class MTNet:
    def __init__(
        self,
        host:str,
        port:int,
        bus:Any,
        key:bytes|None=None,
        iv:bytes|None=None,
        *,
        proxy:str|None=None,
        app_name:str|None=None,
        app_version:str|None=None,
        device_model:str|None=None,
        system_version:str|None=None,
        system_lang_code:str="en",
        lang_pack:str="",
        lang_code:str="en",
        cursor_path: str | Path | None = None,
    )->None:
        self.host=host; self.port=port; self.bus=bus; self.key=key; self.iv=iv
        self.proxy_url = proxy
        self.app_name = app_name
        self.app_version = app_version
        self.device_model = device_model
        self.system_version = system_version
        self.system_lang_code = system_lang_code
        self.lang_pack = lang_pack
        self.lang_code = lang_code
        self.rd: asyncio.StreamReader | None = None; self.wr: asyncio.StreamWriter | None = None; self.buf=bytearray(); self.stop_ev=asyncio.Event(); self.seq=0
        self.pending: dict[int, _PendingEntry] = {}
        self._pending_containers: set[int] = set()
        self._retry_msg_ids: dict[asyncio.Future[dict[str, Any]], int] = {}
        self._key_id_source: bytes | None = None
        self._key_id_value = b""
        self.transport=IntermediateTransport(); self.msg_ids=MsgIdGen(); self.wrote_tag=False
        self.auth_key:bytes|None=None; self.server_salt:bytes=b'\x00'*8; self.session_id=secrets.token_bytes(8)
        self._seen_server_msg_ids: set[int] = set()
        self._pending_acks: set[int] = set()
        self._rx_events: list[dict[str, Any]] | None = None
        self.entities: dict[tuple[str, int], dict[str, Any]] = {}
        self.entity_usernames: dict[str, dict[str, Any]] = {}
        self.dc_auth_keys: dict[int, dict[str, bytes]] = {}
        self.entity_flush_hook: Any | None = None
        self.entity_cache_dirty = False
        self._entity_atime: dict[tuple[str, int], float] = {}
        self._entity_weights: dict[tuple[str, int], float] = {}
        self._user_limit = 3000
        self._chat_limit = 1500
        self._entity_bytes_limit = 512 * 1024
        self.cursor_path = Path(cursor_path) if cursor_path is not None else None
        self.cursor: _Cursor = {}
        self._cursor_dirty = False
        self._cursor_save: asyncio.TimerHandle | None = None
        self._difference_lock = asyncio.Lock()
        if self.cursor_path is not None:
            try:
                loaded = json.loads(self.cursor_path.read_text())
                if isinstance(loaded, dict):
                    self.cursor = {key: int(value) for key, value in cast(dict[str, int], loaded).items() if key in {"pts", "qts", "date", "seq"}}
                    channels = cast(dict[str, Any], loaded).get("channels")
                    if isinstance(channels, dict):
                        self.cursor["channels"] = {int(key): int(value) for key, value in cast(dict[str, int], channels).items()}
            except (OSError, TypeError, ValueError):
                self.cursor = {}
        self.auth_ready=asyncio.Event()
        self.qr_update_ev=asyncio.Event()
        self._init_done=False
        self.api_id:int|None=None
        self.api_hash:str|None=None
        self.bot_token:str|None=None
        self.session:Any|None=None
        try:
            from goygram.schema_manager import cached_schema_layer, CURRENT_LAYER_FLOOR
            self.layer = cached_schema_layer() or CURRENT_LAYER_FLOOR
        except Exception:
            from goygram.schema_manager import CURRENT_LAYER_FLOOR
            self.layer = CURRENT_LAYER_FLOOR
        self._preferred_dc: int | None = None
        self.reader_task: asyncio.Task[None] | None = None
        self._keepalive_task: asyncio.Task[None] | None = None
        self._reader_lock = asyncio.Lock()
        self._auth_lock = asyncio.Lock()

    def update_layer(self, layer: int) -> None:
        self.layer = int(layer)
        self._init_done = False

    def get_cursor(self) -> _Cursor:
        return dict(self.cursor)

    def update_cursor(self, cursor: dict[str, Any]) -> None:
        changed = False
        for key in ("pts", "qts", "date", "seq"):
            value = cursor.get(key)
            current = self.cursor.get(key, -1)
            if isinstance(value, int) and isinstance(current, int) and value > current:
                self.cursor[key] = value
                changed = True
        incoming = cursor.get("channels")
        if isinstance(incoming, dict):
            current_channels = self.cursor.get("channels")
            channels = dict(current_channels) if isinstance(current_channels, dict) else {}
            for channel_id, pts in cast(dict[int | str, Any], incoming).items():
                channel_id = int(channel_id)
                if isinstance(pts, int) and pts > channels.get(channel_id, 0):
                    channels[channel_id] = pts
                    changed = True
            self.cursor["channels"] = channels
        if not changed or self.cursor_path is None:
            return
        self._cursor_dirty = True
        if self._cursor_save is None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                self._flush_cursor()
            else:
                self._cursor_save = loop.call_later(0.05, self._flush_cursor)

    def _flush_cursor(self) -> None:
        if self._cursor_save is not None:
            self._cursor_save.cancel()
            self._cursor_save = None
        path = self.cursor_path
        if not self._cursor_dirty or path is None:
            return
        temp_path: Path | None = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as handle:
                temp_path = Path(handle.name)
                json.dump(self.cursor, handle, separators=(",", ":"))
            os.chmod(temp_path, 0o600)
            os.replace(temp_path, path)
            self._cursor_dirty = False
        except OSError:
            log.warning("Could not save the MTProto update cursor", exc_info=True)
        finally:
            if temp_path is not None and self._cursor_dirty:
                with suppress(OSError):
                    temp_path.unlink()

    def pick(self,obj:dict[str,Any],*keys:str)->Any:
        for k in keys:
            if k in obj: return obj[k]
        return None

    def pack(self, raw:bytes)->bytes: return self.transport.pack(raw)

    def proxy_cfg(self)->ProxyCfg|None:
        if self.proxy_url:
            raw = self.proxy_url
        else:
            raw = (
                os.getenv("ALL_PROXY") or os.getenv("all_proxy")
                or os.getenv("HTTPS_PROXY") or os.getenv("https_proxy")
                or os.getenv("HTTP_PROXY") or os.getenv("http_proxy")
            )
        if not raw:
            return None
        p = urllib.parse.urlparse(raw)
        scheme = p.scheme.lower()
        if scheme not in {"socks5", "socks5h", "http"}:
            return None
        if not p.hostname or not p.port:
            return None
        user = urllib.parse.unquote(p.username) if p.username else None
        pwd = urllib.parse.unquote(p.password) if p.password else None
        return ProxyCfg(scheme, p.hostname, p.port, user, pwd)

    async def open_via_proxy(self, px:ProxyCfg)->tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        rd, wr = await asyncio.open_connection(px.host, px.port)
        try:
            if px.scheme in {"socks5", "socks5h"}:
                await self.socks5_handshake(rd, wr, px, self.host, self.port)
            elif px.scheme == "http":
                await self.http_connect_handshake(rd, wr, px, self.host, self.port)
            else:
                raise ConnectionError(f"Unsupported proxy scheme: {px.scheme}")
        except BaseException:
            wr.close()
            with suppress(Exception):
                await wr.wait_closed()
            raise
        return rd, wr

    async def _read_http_headers(self, rd:asyncio.StreamReader, limit:int=65536)->bytes:
        data = bytearray()
        while b"\r\n\r\n" not in data:
            chunk = await rd.read(4096)
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > limit:
                raise ConnectionError("HTTP proxy response headers are too large")
        return bytes(data)

    async def http_connect_handshake(self, rd:asyncio.StreamReader, wr:asyncio.StreamWriter, px:ProxyCfg, dst_host:str, dst_port:int)->None:
        auth = ""
        if px.user is not None or px.pwd is not None:
            import base64
            token = f"{px.user or ''}:{px.pwd or ''}".encode("utf-8")
            auth = f"Proxy-Authorization: Basic {base64.b64encode(token).decode('ascii')}\r\n"
        req = (
            f"CONNECT {dst_host}:{dst_port} HTTP/1.1\r\n"
            f"Host: {dst_host}:{dst_port}\r\n"
            f"{auth}"
            "Proxy-Connection: Keep-Alive\r\n\r\n"
        ).encode("ascii", errors="ignore")
        wr.write(req); await wr.drain()
        resp = await self._read_http_headers(rd)
        if not resp:
            raise ConnectionError("HTTP proxy closed connection during CONNECT")
        head = resp.split(b"\r\n", 1)[0].decode("iso-8859-1", errors="ignore")
        parts = head.split(" ", 2)
        if len(parts) < 2:
            raise ConnectionError(f"Malformed HTTP proxy response: {head}")
        try:
            status = int(parts[1])
        except Exception:
            raise ConnectionError(f"Malformed HTTP proxy status line: {head}")
        if status != 200:
            raise ConnectionError(f"HTTP proxy CONNECT failed with status {status}: {head}")

    async def socks5_handshake(self, rd:asyncio.StreamReader, wr:asyncio.StreamWriter, px:ProxyCfg, dst_host:str, dst_port:int)->None:
        methods = [0]
        if px.user is not None or px.pwd is not None:
            methods.append(2)
        wr.write(bytes([5, len(methods), *methods])); await wr.drain()
        rsp = await rd.readexactly(2)
        if rsp[0] != 5 or rsp[1] == 0xFF:
            raise ConnectionError(f"SOCKS5 auth method negotiation failed: {rsp.hex()}")
        if rsp[1] == 2:
            u = (px.user or "").encode()
            pw = (px.pwd or "").encode()
            if len(u) > 255 or len(pw) > 255:
                raise ValueError("SOCKS5 username/password too long")
            wr.write(bytes([1, len(u)]) + u + bytes([len(pw)]) + pw); await wr.drain()
            ar = await rd.readexactly(2)
            if ar[1] != 0:
                raise ConnectionError(f"SOCKS5 auth failed: {ar.hex()}")
        host_b = dst_host.encode("idna")
        if len(host_b) > 255:
            raise ValueError("SOCKS5 destination host too long")
        req = bytes([5, 1, 0, 3, len(host_b)]) + host_b + dst_port.to_bytes(2, "big")
        wr.write(req); await wr.drain()
        head = await rd.readexactly(4)
        if head[0] != 5 or head[1] != 0:
            raise ConnectionError(f"SOCKS5 connect failed: {head.hex()}")
        atyp = head[3]
        if atyp == 1:
            await rd.readexactly(4 + 2)
        elif atyp == 3:
            ln = await rd.readexactly(1)
            await rd.readexactly(ln[0] + 2)
        elif atyp == 4:
            await rd.readexactly(16 + 2)
        else:
            raise ConnectionError(f"SOCKS5 reply has unknown ATYP={atyp}")

    async def boot(self)->None:
        if self.rd and self.wr and not self.wr.is_closing(): return
        px = self.proxy_cfg()
        if px is not None:
            self.rd, self.wr = await self.open_via_proxy(px)
        else:
            self.rd,self.wr=await asyncio.open_connection(self.host,self.port)
        self.wr.write(b"\xee\xee\xee\xee"); await self.wr.drain(); self.wrote_tag=True

    def cut(self, limit:int|None=None)->list[bytes]:
        out: list[bytes] = []
        pos = 0
        with memoryview(self.buf) as view:
            while pos + 4 <= len(view):
                size = struct.unpack_from("<I", view, pos)[0]
                end = pos + 4 + size
                if end > len(view):
                    break
                out.append(bytes(view[pos + 4:end]))
                pos = end
                if limit is not None and len(out) >= limit:
                    break
        if pos:
            del self.buf[:pos]
        return out

    def _authorization_key_id(self, key: bytes) -> bytes:
        if key is not self._key_id_source:
            self._key_id_value = sha1(key).digest()[-8:]
            self._key_id_source = key
        return self._key_id_value

    def _log_socket_close(self)->None:
        if self.buf:
            log.debug(f"[RX] Socket closed. Left in buffer: {len(self.buf)} bytes")
            if len(self.buf) >= 4:
                err = int.from_bytes(self.buf[:4], 'little', signed=True)
                log.debug(f"[RX] Possible Telegram int32 error: {err}")

    async def read_packet(self)->bytes:
        reader = self.rd
        if reader is None:
            raise ConnectionError('mt socket is not open')
        while True:
            if self.buf:
                for p in self.cut(1): return p
            raw=await reader.read(65536)
            if not raw:
                self._log_socket_close()
                raise ConnectionError('mt socket closed')
            log.debug("[RX] <<< %s bytes", len(raw))
            if not self.buf and len(raw) >= 4 and struct.unpack_from("<I", raw)[0] == len(raw) - 4:
                return raw[4:]
            self.buf.extend(raw)

    async def invoke_unencrypted(self, body:bytes)->bytes:
        await self.boot(); assert self.wr
        pkt=self.pack(MTMessage.unencrypted(self.msg_ids.next(), body))
        log.debug("[TX] >>> %s bytes", len(pkt))
        self.wr.write(pkt); await self.wr.drain()
        resp=await self.read_packet(); return resp

    def _read_unencrypted_body(self, pkt:bytes)->bytes:
        r=Reader(pkt); _=r.i64(); _=r.i64(); ln=r.i32(); return r.take(ln)

    async def ensure_auth_key(self)->None:
        if self.auth_key is not None and self.auth_ready.is_set():
            self.auth_ready.set()
            return
        async with self._auth_lock:
            if self.auth_key is not None and self.auth_ready.is_set():
                return
            paused = await self._pause_reader()
            try:
                await self._ensure_auth_key_inner()
            finally:
                if paused:
                    await self.ensure_reader()
            self.auth_ready.set()

    async def _pause_reader(self)->bool:
        task = self.reader_task
        if task is None or task.done() or task is asyncio.current_task():
            return False
        async with self._reader_lock:
            self.reader_task = None
        keepalive = self._keepalive_task
        if keepalive is not None:
            keepalive.cancel()
            await asyncio.gather(keepalive, return_exceptions=True)
            self._keepalive_task = None
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return True

    async def _ensure_auth_key_inner(self)->None:
        await self.boot()
        if self.auth_key is not None:
            return
        if rx is None: raise RuntimeError('rx (goygram.ext) is not available')
        nonce=secrets.token_bytes(16)
        codec = MTCodec()
        req_pq=codec.req_pq_multi(nonce)
        res=self._read_unencrypted_body(await self.invoke_unencrypted(req_pq))
        rr=Reader(res); cid=rr.u32()
        if cid != 0x05162463: raise RuntimeError(f'unexpected resPQ cid={cid:x}')
        n=rr.take(16); server_nonce=rr.take(16); pq=rr.tl_bytes(); _vec=rr.u32(); cnt=rr.i32(); fps=[rr.i64() for _ in range(cnt)]
        if n!=nonce: raise RuntimeError('nonce mismatch')
        fp = next((x for x in fps if x in TELEGRAM_RSA_KEYS), None)
        if fp is None:
            raise RuntimeError(f"no known Telegram RSA key fingerprint in resPQ: {fps!r}")
        n_mod = TELEGRAM_RSA_KEYS[fp]
        e=65537
        p,q=sorted(factorize(int.from_bytes(pq,'big')))
        new_nonce=secrets.token_bytes(32)
        inner=codec.p_q_inner_data(
            pq=pq,
            p=p.to_bytes(4,'big'),
            q=q.to_bytes(4,'big'),
            nonce=nonce,
            server_nonce=server_nonce,
            new_nonce=new_nonce,
        )
        enc=rsa_pad_encrypt(inner,n_mod,e)
        dh_req=codec.req_dh_params(
            nonce=nonce,
            server_nonce=server_nonce,
            p=p.to_bytes(4,'big'),
            q=q.to_bytes(4,'big'),
            fp=fp,
            encrypted_data=enc,
        )
        dh=self._read_unencrypted_body(await self.invoke_unencrypted(dh_req))
        rd=Reader(dh); dcid=rd.u32()
        if dcid!=0xd0e8075c: raise RuntimeError(f'unexpected dh params cid={dcid:x}')
        rd_nonce=rd.take(16); rd_server_nonce=rd.take(16); encrypted_answer=rd.tl_bytes()
        if rd_nonce!=nonce or rd_server_nonce!=server_nonce: raise RuntimeError('dh params nonce mismatch')
        tmp_key,tmp_iv=kdf(new_nonce,server_nonce)
        dec=_require_rx().aes_ige_dec(encrypted_answer,tmp_key,tmp_iv)
        answer=dec[20:]
        ra=Reader(answer); aid=ra.u32()
        log.debug(f'[DH] server_DH_inner_data cid={aid:#010x} (expected 0xb5890dba), dec_first32={dec[:32].hex()}')
        if aid!=0xb5890dba: raise RuntimeError(f'unexpected server_DH_inner_data cid={aid:#010x}')
        inner_nonce=ra.take(16); inner_server_nonce=ra.take(16); g=ra.i32(); dh_prime=int.from_bytes(ra.tl_bytes(),'big'); g_a=int.from_bytes(ra.tl_bytes(),'big'); _server_time=ra.i32()
        if inner_nonce!=nonce or inner_server_nonce!=server_nonce: raise RuntimeError('server_DH_inner_data nonce mismatch')
        if sha1(answer[:ra.p]).digest()!=dec[:20]: raise RuntimeError('server_DH_inner_data hash mismatch')
        _check_dh_prime(dh_prime)
        _check_dh_g(dh_prime,g)
        _check_dh_g_a(dh_prime,g_a)
        retry_id=0
        for _attempt in range(2):
            b=int.from_bytes(secrets.token_bytes(256),'big'); g_b=pow(g,b,dh_prime)
            _check_dh_g_a(dh_prime,g_b)
            cli=codec.client_dh_inner(
                nonce=nonce,
                server_nonce=server_nonce,
                retry_id=retry_id,
                g_b=g_b.to_bytes(256,'big'),
            )
            payload=sha1(cli).digest()+cli; payload+=b'\x00'*((16-len(payload)%16)%16)
            enc2=_require_rx().aes_ige_enc(payload,tmp_key,tmp_iv)
            ans_req=codec.set_client_dh_params(
                nonce=nonce,
                server_nonce=server_nonce,
                encrypted_data=enc2,
            )
            ans=self._read_unencrypted_body(await self.invoke_unencrypted(ans_req))
            ca=Reader(ans); c=ca.u32()
            if c not in (0x3bcbf734, 0x46dc1fb9, 0xa69dae02): raise RuntimeError(f'dh_gen not ok: {c:x}')
            if ca.take(16)!=nonce or ca.take(16)!=server_nonce: raise RuntimeError('dh_gen nonce mismatch')
            key=pow(g_a,b,dh_prime).to_bytes(256,'big')
            number={0x3bcbf734:1, 0x46dc1fb9:2, 0xa69dae02:3}[c]
            if ca.take(16)!=_new_nonce_hash(new_nonce,key,number): raise RuntimeError(f'dh_gen new_nonce_hash{number} mismatch')
            if c==0xa69dae02: raise RuntimeError('dh_gen_fail: server rejected the DH exchange')
            if c==0x3bcbf734:
                self.auth_key=key
                self.server_salt=_xor(new_nonce[:8],server_nonce[:8])
                self._init_done=False
                return
            retry_id=int.from_bytes(sha1(key).digest()[:8],'little',signed=True)
        raise RuntimeError('dh_gen retry limit reached')

    def _emit_update(self, event: dict[str, Any]) -> None:
        events = self._rx_events
        if events is not None:
            events.append(event)
        else:
            asyncio.create_task(self.bus.push("mt", event))

    def _dispatch_update(self, update: Any) -> None:
        if not isinstance(update, dict):
            return
        update = cast(dict[str, Any], update)
        peer: dict[str, Any] | None
        update_type = str(update.get("_", "unknown"))
        if update_type == "updateChannelTooLong":
            channel_id = update.get("channel_id")
            if isinstance(channel_id, int):
                if isinstance(update.get("pts"), int):
                    self._update_channel_pts(channel_id, update["pts"])
                asyncio.create_task(self._recover_channel_difference(channel_id))
            return
        if update_type in {"updateNewChannelMessage", "updateEditChannelMessage", "updateDeleteChannelMessages", "updateReadChannelInbox", "updatePinnedChannelMessages", "updateChannelMessageViews"} and isinstance(update.get("channel_id"), int):
            if isinstance(update.get("pts"), int):
                self._update_channel_pts(update["channel_id"], update["pts"])
        raw = update.get("raw")
        if isinstance(raw, str):
            try:
                raw = bytes.fromhex(raw)
            except ValueError:
                raw = None
        if update_type in {"updateChatParticipant", "updateChannelParticipant"}:
            chat_id = update.get("chat_id")
            if update_type == "updateChannelParticipant" and chat_id is None:
                channel_id = update.get("channel_id")
                chat_id = -1000000000000 - int(channel_id) if channel_id is not None else None
            member = {
                "kind": "member",
                "chat_id": chat_id,
                "from_id": update.get("actor_id"),
                "user_id": update.get("user_id"),
                "old_status": update.get("prev_participant"),
                "new_status": update.get("new_participant"),
                "invite": update.get("invite"),
                "date": update.get("date"),
                "qts": update.get("qts"),
                "via_chatlist": update.get("via_chatlist", False),
                "update_type": update_type,
                "raw_update": update,
            }
            self._emit_update(member)
            return
        if update_type in {"updateBotCallbackQuery", "updateInlineBotCallbackQuery"}:
            peer = update.get("peer") or {}
            if not isinstance(peer, dict):
                peer = {}
            peer_kind = peer.get("_")
            chat_id = peer.get("user_id") if peer_kind == "peerUser" else -(peer.get("chat_id") or 0) if peer_kind == "peerChat" else -1000000000000 - peer.get("channel_id", 0) if peer_kind == "peerChannel" else None
            payload = update.get("data")
            if isinstance(payload, str):
                try:
                    payload = bytes.fromhex(payload)
                except ValueError:
                    payload = payload.encode()
            if isinstance(payload, (bytes, bytearray)):
                payload = payload.decode("utf-8", "replace")
            cb = {
                "kind": "cb",
                "src": "mt",
                "update_type": update_type,
                "query_id": update.get("query_id"),
                "msg_id": update.get("msg_id"),
                "chat_id": chat_id,
                "from_id": update.get("user_id"),
                "data": payload,
                "chat_instance": update.get("chat_instance"),
                "raw_update": update,
            }
            self._emit_update(cb)
            return
        if update_type == "updateBotInlineQuery":
            inline = {
                "kind": "inline",
                "src": "mt",
                "update_type": update_type,
                "query_id": update.get("query_id"),
                "from_id": update.get("user_id"),
                "query": update.get("query", ""),
                "offset": update.get("offset", ""),
                "raw_update": update,
            }
            self._emit_update(inline)
            return
        if update_type == "updateBotInlineSend":
            sent = {
                "kind": "update",
                "src": "mt",
                "update_type": update_type,
                "result_id": update.get("id"),
                "from_id": update.get("user_id"),
                "query": update.get("query", ""),
                "msg_id": update.get("msg_id"),
                "raw_update": update,
            }
            self._emit_update(sent)
            return
        if update_type in {"updateNewMessage", "updateNewChannelMessage", "updateEditMessage", "updateEditChannelMessage", "updateShortMessage", "updateShortChatMessage", "updateShortSentMessage"}:
            message: dict[str, Any] | str | None = update.get("message")
            if update_type in {"updateShortMessage", "updateShortChatMessage", "updateShortSentMessage"}:
                parsed = self._parse_new_message(update)
            elif isinstance(message, dict):
                parsed = self._parse_new_message(message)
            else:
                parsed = None
            if parsed:
                parsed["kind"] = "edit" if update_type.startswith("updateEdit") else "msg"
                parsed["update_type"] = update_type
                parsed["raw_update"] = update
                self._emit_update(parsed)
                return
        if update_type in {"updateUserTyping", "updateChatUserTyping", "updateChannelUserTyping", "updateEncryptedChatTyping"}:
            action: dict[str, object] | None = update.get("action")
            typing_kind = "typing"
            if isinstance(action, dict):
                typing_kind = "cancel" if action.get("_") == "sendMessageCancelAction" else "typing"
            chat_id = update.get("chat_id") or update.get("channel_id") or update.get("user_id")
            if update_type == "updateChannelUserTyping" and isinstance(update.get("channel_id"), int):
                chat_id = -1000000000000 - update["channel_id"]
            elif update_type == "updateChatUserTyping" and isinstance(chat_id, int):
                chat_id = -chat_id
            evt = {
                "kind": "update",
                "src": "mt",
                "update_type": update_type,
                "typing": typing_kind,
                "chat_id": chat_id,
                "from_id": update.get("user_id") or update.get("from_id"),
                "action": action,
                "raw_update": update,
            }
            self._emit_update(evt)
            return
        if update_type in {"updateStory", "updateReadStories", "updateStoryID", "updateStoriesStealthMode", "updateSentStoryReaction"}:
            story: dict[str, object] | None = update.get("story")
            peer = update.get("peer") or {}
            if not isinstance(peer, dict):
                peer = {}
            peer_kind = peer.get("_")
            peer_user_id = peer.get("user_id")
            peer_channel_id = peer.get("channel_id")
            owner_id = peer_user_id if peer_kind == "peerUser" else -peer_channel_id if peer_kind == "peerChannel" and isinstance(peer_channel_id, int) else update.get("user_id")
            evt = {
                "kind": "update",
                "src": "mt",
                "update_type": update_type,
                "owner_id": owner_id,
                "story_id": (story.get("id") if isinstance(story, dict) else None) or update.get("story_id") or update.get("max_id"),
                "story": story,
                "raw_update": update,
            }
            self._emit_update(evt)
            return
        if update_type in {"updateFolderPeers", "updateDialogFilter", "updateDialogFilterOrder", "updateDialogFilters"}:
            evt = {
                "kind": "update",
                "src": "mt",
                "update_type": update_type,
                "folder_id": update.get("folder_id") or update.get("id"),
                "order": update.get("order"),
                "peers": update.get("peers"),
                "raw_update": update,
            }
            self._emit_update(evt)
            return
        if update_type == "updateBotChatBoost":
            boost = update.get("boost")
            channel_id = update.get("channel_id")
            evt = {
                "kind": "update",
                "src": "mt",
                "update_type": update_type,
                "boost": boost,
                "chat_id": -1000000000000 - channel_id if isinstance(channel_id, int) else None,
                "from_id": update.get("user_id"),
                "raw_update": update,
            }
            self._emit_update(evt)
            return
        if update_type in {"updateMessageReactions", "updateBotMessageReaction", "updateBotMessageReactions"}:
            reactor = update.get("actor_id") or update.get("user_id") or update.get("from_id")
            channel_id = update.get("channel_id")
            evt = {
                "kind": "update",
                "src": "mt",
                "update_type": update_type,
                "chat_id": -1000000000000 - channel_id if isinstance(channel_id, int) else update.get("chat_id"),
                "msg_id": update.get("msg_id") or update.get("message_id") or update.get("id"),
                "reactions": update.get("reactions") or update.get("new_reactions"),
                "from_id": reactor,
                "raw_update": update,
            }
            self._emit_update(evt)
            return
        if update_type in {"updatePendingJoinRequests", "updateBotChatInviteRequester"}:
            peer = update.get("peer") or {}
            if not isinstance(peer, dict):
                peer = {}
            peer_kind = peer.get("_")
            peer_chat_id = peer.get("chat_id")
            peer_channel_id = peer.get("channel_id")
            chat_id = peer_chat_id if peer_kind == "peerChat" else -1000000000000 - peer_channel_id if peer_kind == "peerChannel" and isinstance(peer_channel_id, int) else None
            if isinstance(chat_id, int) and peer_kind == "peerChat":
                chat_id = -chat_id
            evt = {
                "kind": "update",
                "src": "mt",
                "update_type": update_type,
                "chat_id": chat_id,
                "from_id": update.get("user_id") or update.get("actor_id"),
                "invite": update.get("invite") or update.get("invite_about"),
                "recent_requesters": update.get("recent_requesters"),
                "raw_update": update,
            }
            self._emit_update(evt)
            return
        if update_type == "updateDraftMessage":
            peer = update.get("peer") or {}
            if not isinstance(peer, dict):
                peer = {}
            peer_kind = peer.get("_")
            peer_user_id = peer.get("user_id")
            peer_chat_id = peer.get("chat_id")
            peer_channel_id = peer.get("channel_id")
            draft_chat = peer_user_id if peer_kind == "peerUser" else -peer_chat_id if peer_kind == "peerChat" and isinstance(peer_chat_id, int) else -1000000000000 - peer_channel_id if peer_kind == "peerChannel" and isinstance(peer_channel_id, int) else None
            evt = {
                "kind": "update",
                "src": "mt",
                "update_type": update_type,
                "chat_id": draft_chat,
                "draft": update.get("draft"),
                "raw_update": update,
            }
            self._emit_update(evt)
            return
        if update_type in {"updatePinnedMessages", "updatePinnedChannelMessages"}:
            channel_id = update.get("channel_id")
            evt = {
                "kind": "update",
                "src": "mt",
                "update_type": update_type,
                "chat_id": -1000000000000 - channel_id if isinstance(channel_id, int) else update.get("chat_id"),
                "msg_ids": update.get("messages"),
                "pinned": bool(update.get("pinned", True)),
                "pts": update.get("pts"),
                "raw_update": update,
            }
            self._emit_update(evt)
            return
        if update_type in {"updateReadHistoryInbox", "updateReadHistoryOutbox", "updateReadChannelInbox", "updateReadChannelOutbox", "updateReadMessagesContents", "updateReadChannelDiscussionInbox", "updateReadChannelDiscussionOutbox"}:
            peer = update.get("peer") or {}
            if not isinstance(peer, dict):
                peer = {}
            peer_kind = peer.get("_")
            peer_user_id = peer.get("user_id")
            peer_chat_id = peer.get("chat_id")
            peer_channel_id = peer.get("channel_id")
            read_chat = peer_user_id if peer_kind == "peerUser" else -peer_chat_id if peer_kind == "peerChat" and isinstance(peer_chat_id, int) else -1000000000000 - peer_channel_id if peer_kind == "peerChannel" and isinstance(peer_channel_id, int) else None
            channel_id = update.get("channel_id")
            evt = {
                "kind": "update",
                "src": "mt",
                "update_type": update_type,
                "chat_id": -1000000000000 - channel_id if isinstance(channel_id, int) else read_chat,
                "max_id": update.get("max_id") or update.get("max_read_id"),
                "raw_update": update,
            }
            self._emit_update(evt)
            return
        if update_type in {"updateUserStatus", "updateUserName", "updateUserPhone", "updateUserEmojiStatus", "updatePeerBlocked", "updatePrivacy", "updateUser"}:
            evt = {
                "kind": "update",
                "src": "mt",
                "update_type": update_type,
                "user_id": update.get("user_id") or update.get("user") if not isinstance(update.get("user"), dict) else cast(dict[str, object], update.get("user") or {}).get("id"),
                "status": update.get("status"),
                "raw_update": update,
            }
            self._emit_update(evt)
            return
        if update_type == "updateServiceNotification":
            evt = {
                "kind": "update",
                "src": "mt",
                "update_type": update_type,
                "type": update.get("type"),
                "text": update.get("message", {}).get("message", "") if isinstance(update.get("message"), dict) else update.get("message", ""),
                "msg": update.get("message"),
                "inbox_date": update.get("inbox_date"),
                "raw_update": update,
            }
            self._emit_update(evt)
            return
        if update_type in {"updateDeleteMessages", "updateDeleteChannelMessages"}:
            channel_id = update.get("channel_id")
            evt = {
                "kind": "update",
                "src": "mt",
                "update_type": update_type,
                "chat_id": -1000000000000 - channel_id if isinstance(channel_id, int) else None,
                "msg_ids": update.get("messages"),
                "pts": update.get("pts"),
                "raw_update": update,
            }
            self._emit_update(evt)
            return
        self._emit_update({"kind": "update", "update_type": update_type, "raw": update})

    def _dispatch_updates(self, result: Any) -> None:
        if not isinstance(result, dict):
            return
        result = cast(dict[str, Any], result)
        self.update_cursor(result)
        state: dict[str, Any] | None = result.get("state")
        if isinstance(state, dict):
            self.update_cursor(state)
        self._ingest_entities(result)
        recovered: list[dict[str, Any] | None] | None = result.get("new_messages")
        if isinstance(recovered, list):
            for message in recovered:
                if not isinstance(message, dict):
                    continue
                parsed = self._parse_new_message(message)
                if parsed is None:
                    continue
                parsed["update_type"] = "updateNewMessage"
                parsed["raw_update"] = message
                self._emit_update(parsed)
        other: list[object] | None = result.get("other_updates")
        if isinstance(other, list):
            for update in other:
                self._dispatch_update(update)
        if result.get("_") == "updatesTooLong":
            asyncio.create_task(self._recover_difference())
            return
        nested = result.get("result")
        if isinstance(nested, dict):
            self._dispatch_updates(nested)
            return
        updates: list[object] | None = result.get("updates")
        if isinstance(updates, list):
            for update in updates:
                self._dispatch_update(update)
            return
        if result.get("_") == "updateShort" and isinstance(result.get("update"), dict):
            self._dispatch_update(result["update"])
            return
        if str(result.get("_", "")).startswith("update"):
            self._dispatch_update(result)

    async def _post_reconnect_recovery(self) -> None:
        try:
            await asyncio.sleep(0.5)
            if self._difference_lock.locked():
                return
            if "pts" in self.cursor:
                await self._recover_difference()
                return
            state = await self.call("updates.getState")
            self.update_cursor(state)
        except Exception as exc:
            log.error("MTProto post-reconnect recovery failed: %s: %s", type(exc).__name__, exc)

    async def _recover_difference(self) -> None:
        if self._difference_lock.locked():
            return
        async with self._difference_lock:
            if "pts" not in self.cursor:
                return
            for _ in range(16):
                kwargs = {key: self.cursor[key] for key in ("pts", "qts", "date", "seq") if key in self.cursor}
                try:
                    result = await self.call("updates.getDifference", **kwargs)
                except Exception as exc:
                    if "PERSISTENT_TIMESTAMP_INVALID" in str(exc) or "PERSISTENT_TIMESTAMP_OUTDATED" in str(exc):
                        try:
                            state = await self.call("updates.getState")
                            self.update_cursor(state)
                            continue
                        except Exception as state_exc:
                            log.warning("MTProto state resync failed: %s", state_exc)
                    log.warning("MTProto update difference recovery failed: %s", exc)
                    return
                ctor = str(result.get("_", ""))
                if ctor == "updates.differenceTooLong":
                    state = await self.call("updates.getState")
                    self.update_cursor(state)
                    return
                self._dispatch_updates(result)
                if ctor != "updates.differenceSlice":
                    return
                intermediate: dict[str, Any] | None = result.get("intermediate_state")
                if isinstance(intermediate, dict):
                    self.update_cursor(intermediate)

    def _channel_pts(self, channel_id: int) -> int:
        try:
            channels = self.cursor.get("channels")
            return int(channels.get(int(channel_id), 0)) if isinstance(channels, dict) else 0
        except (TypeError, ValueError):
            return 0

    def _update_channel_pts(self, channel_id: int, pts: int) -> None:
        self.update_cursor({"channels": {int(channel_id): int(pts)}})

    async def _recover_channel_difference(self, channel_id: int, force: bool = False) -> None:
        peer = None
        try:
            peer = await self.resolve_peer(-1000000000000 - int(channel_id))
        except Exception:
            pass
        if not isinstance(peer, dict) or cast(dict[str, object], peer).get("_") != "inputPeerChannel":
            return
        pts = self._channel_pts(channel_id)
        if pts <= 0:
            return
        filter_ctor = {"_": "channelMessagesFilterEmpty"}
        for _ in range(16):
            try:
                result = await self.call("updates.getChannelDifference", channel=peer, filter=filter_ctor, pts=pts, limit=100, force=force)
            except Exception as exc:
                log.warning("MTProto channel difference recovery failed for %s: %s", channel_id, exc)
                return
            ctor = str(result.get("_", ""))
            if ctor == "updates.channelDifferenceTooLong":
                dialog: dict[str, int] | None = result.get("dialog")
                if isinstance(dialog, dict) and isinstance(dialog.get("pts"), int):
                    self._update_channel_pts(channel_id, dialog["pts"])
                return
            new_pts = result.get("pts")
            if ctor == "updates.channelDifference" and isinstance(new_pts, int):
                self._update_channel_pts(channel_id, new_pts)
            messages: list[dict[str, Any] | None] | None = result.get("messages")
            if isinstance(messages, list):
                for message in messages:
                    if isinstance(message, dict):
                        parsed = self._parse_new_message(message)
                        if parsed is not None:
                            parsed["update_type"] = "updateNewChannelMessage"
                            parsed["raw_update"] = message
                            self._emit_update(parsed)
            other: list[object] | None = result.get("other_updates")
            if isinstance(other, list):
                for update in other:
                    self._dispatch_update(update)
            if ctor != "updates.channelDifference" or not result.get("pending_updates", []):
                return
            if isinstance(new_pts, int):
                pts = new_pts

    def _ingest_entities(self, result: dict[str, Any]) -> None:
        changed = False
        for key, kind in (("users", "user"), ("chats", "chat")):
            values: list[dict[str, Any] | None] | None = result.get(key)
            if not isinstance(values, list):
                continue
            for entity in values:
                if not isinstance(entity, dict) or not isinstance(entity.get("id"), int):
                    continue
                item = dict(entity)
                slot = (kind, int(item["id"]))
                prev = self.entities.get(slot)
                if prev is not None:
                    old_h = prev.get("access_hash")
                    if old_h and not item.get("access_hash"):
                        item["access_hash"] = old_h
                    old_u = prev.get("username")
                    if old_u and not item.get("username"):
                        item["username"] = old_u
                self.entities[slot] = item
                changed = True
                username = item.get("username")
                if isinstance(username, str) and username:
                    self.entity_usernames[username.casefold()] = item
        if changed:
            self._entity_cache_maybe_flush()

    def _entity_keep_fields(self, entity: dict[str, Any]) -> dict[str, Any]:
        return {k: entity[k] for k in ("_", "id", "access_hash", "username") if k in entity}

    def _entity_touch(self, key: tuple[str, int]) -> None:
        self._entity_atime[key] = time.monotonic()

    def _entity_pinned(self, kind: str, entity: dict[str, Any]) -> bool:
        uid = entity.get("id")
        if not isinstance(uid, int):
            return False
        if kind == "user" and uid == getattr(self, "self_id", None):
            return True
        return bool(self._entity_weights.get((kind, uid)))

    def snapshot_entity_cache(self) -> dict[str, Any]:
        users: list[dict[str, Any]] = []
        chats: list[dict[str, Any]] = []
        for (kind, _id), entity in self.entities.items():
            item = self._entity_keep_fields(entity)
            if kind == "user":
                users.append(item)
            else:
                chats.append(item)
        return {"users": users, "chats": chats}

    def merge_entity_cache(self, old: dict[str, Any] | None, new: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(old, dict):
            old = {}
        out: dict[str, Any] = {"users": [], "chats": []}
        for key in ("users", "chats"):
            by_id: dict[int, dict[str, Any]] = {}
            old_entities: list[dict[str, Any] | None] = old.get(key) or []
            for entity in old_entities:
                if isinstance(entity, dict) and isinstance(entity.get("id"), int):
                    by_id[int(entity["id"])] = entity
            new_entities: list[dict[str, Any] | None] = new.get(key) or []
            for entity in new_entities:
                if not isinstance(entity, dict) or not isinstance(entity.get("id"), int):
                    continue
                eid = int(entity["id"])
                prev = by_id.get(eid)
                if prev is not None and prev.get("access_hash") and not entity.get("access_hash"):
                    entity = {**entity, "access_hash": prev["access_hash"]}
                if prev is not None and prev.get("username") and not entity.get("username"):
                    entity = {**entity, "username": prev["username"]}
                by_id[eid] = entity
            out[key] = list(by_id.values())
        return out

    def restore_entity_cache(self, data: dict[str, Any] | None) -> None:
        if not isinstance(data, dict):
            return
        self._ingest_entities(data)
        self.entity_cache_dirty = False
        now = time.monotonic()
        for key in self.entities:
            self._entity_atime.setdefault(key, now)

    def _entity_cache_maybe_flush(self) -> None:
        self.entity_cache_dirty = True
        hook = self.entity_flush_hook
        if hook is None:
            return
        try:
            hook()
        except Exception:
            pass

    def _parse_phone_code_hash(self, result:bytes)->str|None:
        try:
            r = Reader(result)
            cid = r.u32()
            if cid == 0xf8827ebf:
                _ = r.tl_bytes()
                return r.tl_string()
            if cid == 0xd7cef980:
                _ = r.tl_bytes()
                return r.tl_string()
            if cid != 0x5e002502:
                return None
            flags = r.u32()
            st = r.u32()

            if st in {0x3dbb5986, 0xc000bba2, 0x5353e5a7}:
                _ = r.i32()
            elif st == 0xab03c6d9:
                _ = r.tl_string()
            elif st == 0x82006484:
                _ = r.tl_bytes()
                _ = r.i32()
            elif st == 0xf450f59b:
                type_flags = r.u32()
                if type_flags & (1 << 0) or type_flags & (1 << 1):
                    pass
                _ = r.tl_string()
                _ = r.i32()
                if type_flags & (1 << 3):
                    _ = r.i32()
                if type_flags & (1 << 4):
                    _ = r.i32()
            elif st == 0xa5491dea:
                _ = r.u32()
            elif st == 0xd9565c39:
                _ = r.tl_string()
                _ = r.i32()
            elif st == 0x9fd736:
                type_flags = r.u32()
                if type_flags & (1 << 0):
                    _ = r.tl_bytes()
                if type_flags & (1 << 2):
                    _ = r.i64()
                    _ = r.tl_bytes()
                if type_flags & (1 << 1):
                    _ = r.tl_string()
                    _ = r.i32()
                _ = r.i32()
            elif st in {0xa416ac81, 0xb37794af}:
                type_flags = r.u32()
                if type_flags & 1:
                    _ = r.tl_string()
            else:
                return None
            if flags & (1 << 1):
                _ = r.u32()
            if flags & (1 << 2):
                _ = r.i32()
            return r.tl_string()
        except (IndexError, struct.error, UnicodeError, ValueError):
            return None

    def _handle_encrypted_packet(self, pkt:bytes)->None:
        if not self.auth_key or rx is None:
            return
        if len(pkt) < 24:
            return
        try:
            msg_id, _seq, msg = _require_rx().mtproto_open(pkt, self.auth_key, self._authorization_key_id(self.auth_key), self.session_id)
        except ValueError as exc:
            log.warning("MTProto packet rejected: %s", exc)
            return
        self._consume_message(msg, msg_id, _seq)

    def _track_message(self, inner_id: int, seq: int, cid: int) -> bool:
        if seq & 1:
            self._pending_acks.add(inner_id)
        if inner_id in self._seen_server_msg_ids and cid != 0x73f1f8dc:
            return False
        self._seen_server_msg_ids.add(inner_id)
        if len(self._seen_server_msg_ids) > 4096:
            self._seen_server_msg_ids = set(list(self._seen_server_msg_ids)[-2048:])
        return True

    def _finish_rpc(self, req_msg_id: int, result: bytes) -> None:
        entry = self.pending.pop(req_msg_id, None)
        if not isinstance(entry, tuple):
            return
        fut = entry[0]
        if fut.done():
            return
        try:
            parsed = self._parse_rpc_result(result)
            dispatch_chat_id = entry[2] if len(entry) > 2 else None
            dispatch_message_text = entry[3] if len(entry) > 3 else None
            if dispatch_chat_id is not None or dispatch_message_text is not None:
                self._annotate_short_sent(parsed, dispatch_chat_id, dispatch_message_text)
            self._dispatch_updates(parsed.get("result") if len(parsed) == 2 and parsed.get("ok") is True else parsed)
            fut.set_result(parsed)
            if self._pending_containers:
                for container_id in tuple(self._pending_containers):
                    container = self.pending.get(container_id)
                    if not isinstance(container, dict) or all(sub_id not in self.pending for sub_id in container["msg_ids"]):
                        self.pending.pop(container_id, None)
                        self._pending_containers.discard(container_id)
        except GoyGramError as exc:
            fut.set_exception(exc)
        except Exception as exc:
            fut.set_exception(exc)
        return

    def _consume_message(self, inner: bytes, inner_id: int | None = None, seq: int = 0) -> None:
        if len(inner) < 4:
            return
        cid = struct.unpack_from("<I", inner)[0]
        if inner_id is not None and not self._track_message(inner_id, seq, cid):
            return
        if b'\x91\xe6\x4f\x56' in inner:
            self.qr_update_ev.set()
        if cid == 0xf35c6d01:
            if len(inner) < 12:
                return
            req_msg_id = struct.unpack_from("<q", inner, 4)[0]
            result = inner[12:]
            self._finish_rpc(req_msg_id, result)
            return
        try:
            decoded = _require_rx().deserialize_constructor(inner)
            if isinstance(decoded, dict):
                decoded_type = str(decoded.get("_", ""))
                if decoded_type == "pong":
                    pong_msg_id = decoded.get("msg_id")
                    entry = self.pending.pop(pong_msg_id, None) if isinstance(pong_msg_id, int) else None
                    if isinstance(entry, tuple) and not entry[0].done():
                        entry[0].set_result({"ok": True, "result": decoded})
                    return
                if decoded_type in {"updates", "updatesCombined", "updateShort", "updatesTooLong"}:
                    self._dispatch_updates(decoded)
                    return
                if decoded_type.startswith("update"):
                    self._dispatch_update(decoded)
                    return
        except Exception:
            pass
        rm = Reader(inner)
        rm.p = 4
        if cid == 0x73f1f8dc:
            try:
                cnt = rm.i32()
            except Exception:
                return
            for _ in range(max(cnt, 0)):
                try:
                    _m_id = rm.i64(); _seqno = rm.i32(); mlen = rm.i32()
                    chunk = rm.take(mlen)
                except Exception:
                    return
                self._consume_message(chunk, _m_id, _seqno)
            return
        if cid in {0x313bc7f8, 0x4d6deea5, 0x9015e101}:
            try:
                decoded = _require_rx().deserialize_constructor(inner)
                if isinstance(decoded, dict):
                    self._dispatch_update(decoded)
            except Exception:
                pass
            return
        if cid in {0x74ae4240, 0x725b04c3}:
            try:
                decoded = _require_rx().deserialize_constructor(inner)
                if isinstance(decoded, dict) and (
                    isinstance(decoded.get("updates"), list)
                    or str(decoded.get("_", "")).startswith("update")
                ):
                    self._dispatch_updates(decoded)
                    return
            except Exception:
                pass
            return
        if cid in {0x1f2b0afd, 0x62ba04d9}:
            try:
                decoded = _require_rx().deserialize_constructor(inner)
                if isinstance(decoded, dict):
                    self._dispatch_update(decoded)
            except Exception:
                pass
            return
        if cid == 0x78d4dec1:
            try:
                decoded = _require_rx().deserialize_constructor(inner)
                if isinstance(decoded, dict):
                    self._dispatch_updates(decoded)
            except Exception:
                pass
            return
        if cid == 0x3072cfa1:
            try:
                import gzip as _gz
                packed = rm.tl_bytes()
                decompressed = _gz.decompress(packed)
                self._consume_message(decompressed)
            except Exception:
                pass
            return
        if cid in {0xf2ebdb4e, 0xe5bdf8de, 0xc32d5b12, 0xc01e857f}:
            try:
                decoded = _require_rx().deserialize_constructor(inner)
                if isinstance(decoded, dict):
                    self._dispatch_update(decoded)
            except Exception:
                pass
            return
        if cid == 0xedab447b:
            try:
                bad_msg_id = rm.i64()
                _bad_seq = rm.i32()
                _error_code = rm.i32()
                new_salt = int.from_bytes(rm.take(8), 'little', signed=False)
                self.server_salt = new_salt.to_bytes(8, 'little')
                self._init_done = False
                log.info('Server salt updated to 0x%x, retrying msg %s', new_salt, bad_msg_id)
                entry = self.pending.pop(bad_msg_id, None)
                self._pending_containers.discard(bad_msg_id)
                if entry is None:
                    return
                if isinstance(entry, dict) and entry.get('type') == 'container':
                    new_sub_ids: list[int] = []
                    saved_objs: list[dict[str, Any]] = []
                    for old_sub_id in entry['msg_ids']:
                        sub_entry = self.pending.pop(old_sub_id, None)
                        if sub_entry is None:
                            continue
                        if isinstance(sub_entry, tuple):
                            fut2, saved_obj2 = sub_entry[0], sub_entry[1]
                        else:
                            continue
                        if fut2.done():
                            continue
                        new_id = self.msg_ids.next()
                        self.pending[new_id] = sub_entry
                        new_sub_ids.append(new_id)
                        saved_objs.append(saved_obj2)
                    if new_sub_ids:
                        new_container_id = self.msg_ids.next()
                        self.pending[new_container_id] = {'type': 'container', 'msg_ids': new_sub_ids}
                        self._pending_containers.add(new_container_id)
                        asyncio.create_task(self._resend_container(new_container_id, saved_objs, new_sub_ids))
                else:
                    if isinstance(entry, tuple):
                        fut, saved_obj = entry[0], entry[1]
                    else:
                        return
                    if not fut.done():
                        new_msg_id = self.msg_ids.next()
                        self.pending[new_msg_id] = entry
                        if len(entry) == 4:
                            self._retry_msg_ids[fut] = new_msg_id
                        asyncio.create_task(self._resend(new_msg_id, saved_obj))
            except Exception as exc:
                log.error('bad_server_salt handler error: %r', exc)
            return
        if cid == 0xa7eff811:
            try:
                bad_msg_id = rm.i64()
                _bad_seq = rm.i32()
                _error_code = rm.i32()
                log.warning('bad_msg_notification for msg_id=%s code=%s', bad_msg_id, _error_code)
                entry = self.pending.pop(bad_msg_id, None)
                self._pending_containers.discard(bad_msg_id)
                if isinstance(entry, tuple):
                    fut = entry[0]
                    if not fut.done():
                        fut.set_exception(ConnectionError(f'bad_msg_notification code={_error_code}'))
            except Exception:
                pass
            return
        if cid == 0x9ec20908:
            try:
                _first_msg_id = rm.i64()
                _unique_id = rm.i64()
                new_salt = int.from_bytes(rm.take(8), 'little', signed=False)
                self.server_salt = new_salt.to_bytes(8, 'little')
                self._init_done = False
                log.info('New session created, salt=0x%x', new_salt)
            except Exception:
                pass
            return
        if cid in {0xd087663a, 0x985d3abb}:
            try:
                decoded = _require_rx().deserialize_constructor(inner)
                if isinstance(decoded, dict):
                    self._dispatch_update(decoded)
            except Exception:
                pass
            return
        if cid == 0x62d6b459:
            return
            try:
                _flags = rm.i32()
                _msg_id = rm.i32()
                _pts = rm.i32()
                _pts_count = rm.i32()
                _date = rm.i32()
                if _flags & (1 << 2):
                    _ = rm.tl_bytes()
                if _flags & (1 << 9):
                    _cnt = rm.i32()
                    for _ in range(_cnt):
                        _ = rm.i32() if rm.i32() else None
            except Exception:
                pass
            return
        try:
            decoded = _require_rx().deserialize_constructor(inner)
            if isinstance(decoded, dict) and str(decoded.get("_", "")).startswith("update"):
                self._dispatch_update(decoded)
                return
        except Exception:
            pass
        log.debug("Unhandled update cid=0x%08x", cid)
        return


    def _parse_auth_result(self, result:bytes)->dict[str,Any]|None:
        if len(result) < 8:
            return None
        cid = int.from_bytes(result[:4], "little")
        if cid == 0x44747e9a:
            return {"ok": True, "auth_key": self.auth_key or b""}
        if cid != 0x2ea2c0d4:
            return None
        p = 4
        flags = int.from_bytes(result[p:p+4], "little", signed=True); p += 4
        if flags & (1 << 1):
            p += 4
        if flags & (1 << 0):
            p += 4
        if flags & (1 << 2):
            _, p = _tl_bytes_at(result, p)
        user = _parse_user_obj(result[p:])
        out: dict[str, Any] = {"ok": True, "auth_key": self.auth_key or b""}
        if user is not None:
            out["user"] = user
        return out

    def _parse_account_password(self, result:bytes)->dict[str,Any]|None:
        if len(result) < 8:
            return None
        if int.from_bytes(result[:4], "little") != 0x957b50fb:
            return None
        p = 4
        flags = int.from_bytes(result[p:p+4], "little", signed=True); p += 4
        out:dict[str,Any] = {
            "ok": True,
            "has_recovery": bool(flags & (1 << 0)),
            "has_secure_values": bool(flags & (1 << 1)),
            "has_password": bool(flags & (1 << 2)),
        }
        if flags & (1 << 2):
            if p + 4 > len(result):
                return None
            algo_cid = int.from_bytes(result[p:p+4], "little"); p += 4
            if algo_cid != 0x3a912d4a:
                return {
                    "ok": False,
                    "error": f"UNSUPPORTED_PASSWORD_ALGO_{algo_cid:x}",
                    "error_message": f"UNSUPPORTED_PASSWORD_ALGO_{algo_cid:x}",
                }
            salt1, p = _tl_bytes_at(result, p)
            salt2, p = _tl_bytes_at(result, p)
            g = int.from_bytes(result[p:p+4], "little", signed=True); p += 4
            prime, p = _tl_bytes_at(result, p)
            srp_b, p = _tl_bytes_at(result, p)
            srp_id = int.from_bytes(result[p:p+8], "little", signed=True); p += 8
            out["current_algo"] = {"salt1": salt1, "salt2": salt2, "g": g, "p": prime}
            out["srp_B"] = srp_b
            out["srp_id"] = srp_id
        if flags & (1 << 3):
            hint, p = _tl_bytes_at(result, p)
            out["hint"] = hint.decode("utf-8", errors="ignore")
        return out

    def _parse_login_token(self, result:bytes)->dict[str,Any]|None:
        if len(result) < 4: return None
        cid = int.from_bytes(result[:4], "little")
        if cid == 0x629f1980:
            r = Reader(result)
            r.u32()
            expires = r.i32()
            token = r.tl_bytes()
            return {"ok": True, "type": "loginToken", "expires": expires, "token": token}
        if cid == 0x068e9916:
            r = Reader(result)
            r.u32()
            dc_id = r.i32()
            token = r.tl_bytes()
            return {"ok": True, "type": "loginTokenMigrateTo", "dc_id": dc_id, "token": token}
        if cid == 0x390d5c5e:
            r = Reader(result)
            r.u32()
            auth_bytes = result[r.p:]
            parsed = self._parse_auth_result(auth_bytes)
            if parsed:
                parsed["type"] = "loginTokenSuccess"
                return parsed
            return {"ok": True, "type": "loginTokenSuccess", "raw": auth_bytes.hex()}
        return None

    def _parse_rpc_result(self, result:bytes)->dict[str,Any]:
        cid = int.from_bytes(result[:4], "little") if len(result) >= 4 else 0
        if len(result) >= 4:
            if cid == 0x2144ca19:
                r = Reader(result)
                _ = r.u32()
                ec = r.i32()
                em = r.tl_bytes().decode("utf-8", errors="ignore")
                from goygram.errors import rpc_error
                raise rpc_error(ec, em)
            if cid == 0x3072cfa1:
                import gzip as _gz
                try:
                    packed = Reader(result)
                    packed.u32()
                    compressed = packed.tl_bytes()
                    result = _gz.decompress(compressed)
                except Exception:
                    pass
                else:
                    return self._parse_rpc_result(result)
        structured_ok = False
        structured: dict[str, Any] | list[object] | None = None
        try:
            deserializer = getattr(rx, "deserialize_constructor", None)
            if deserializer is None:
                raise RuntimeError("structured TL deserializer is unavailable")
            structured = cast(dict[str, Any] | list[object], deserializer(result))
            structured_ok = True
            payload: dict[str, Any] | None = structured.get("result", structured) if isinstance(structured, dict) else None
            if isinstance(payload, dict) and payload.get("_") in {
                "auth.sentCode",
                "auth.sentCodeSuccess",
                "auth.sentCodePaymentRequired",
            }:
                phone_code_hash = payload.get("phone_code_hash")
                if phone_code_hash:
                    return {"ok": True, "phone_code_hash": str(phone_code_hash)}
        except Exception:
            pass
        if cid in (0x44747e9a, 0x2ea2c0d4):
            auth = self._parse_auth_result(result)
            if auth is not None:
                return auth
        if cid == 0x957b50fb:
            pwd = self._parse_account_password(result)
            if pwd is not None:
                return pwd
        if cid in (0xf8827ebf, 0xd7cef980, 0x5e002502):
            phone_code_hash = self._parse_phone_code_hash(result)
            if phone_code_hash:
                return {"ok": True, "phone_code_hash": phone_code_hash}
        if cid in (0x629f1980, 0x068e9916, 0x390d5c5e):
            login_token = self._parse_login_token(result)
            if login_token is not None:
                return login_token
        try:
            parsed = structured if structured_ok else _require_rx().deserialize_constructor(result)
            if isinstance(parsed, dict) and parsed.get("_") == "rpc_result":
                return {"ok": True, "result": parsed.get("result", parsed)}
            return {"ok": True, "result": parsed}
        except Exception as exc:
            log.warning("MTProto schema decode failed: %s", exc)
            return {"ok": False, "error": "SCHEMA_DECODE_FAILED", "error_message": str(exc), "raw_result_hex": result[:4096].hex()}

    def _resolve_peer(self, obj:dict[str,Any])->bytes:
        chat_id = obj.get('chat_id') or obj.get('peer')
        access_hash = obj.get('access_hash', 0)
        if chat_id is None:
            return bytes(_require_rx().serialize_constructor('inputPeerSelf', {}))
        if isinstance(chat_id, bytes):
            return chat_id
        if isinstance(chat_id, str):
            if chat_id in ('self', 'me'):
                return bytes(_require_rx().serialize_constructor('inputPeerSelf', {}))
            if chat_id.lstrip('-').isdigit():
                chat_id = int(chat_id)
            else:
                entity = self.entity_usernames.get(chat_id.lstrip("@").casefold())
                if entity is None:
                    raise ValueError('username peer requires explicit entity resolution')
                chat_id = int(entity["id"])
                access_hash = entity.get("access_hash", 0)
                if entity.get("_") in {"channel", "channelForbidden"}:
                    chat_id = -1000000000000 - chat_id
        if isinstance(chat_id, int):
            if chat_id == 0:
                return bytes(_require_rx().serialize_constructor('inputPeerSelf', {}))
            if chat_id > 0:
                if chat_id == getattr(self, 'self_id', None):
                    return bytes(_require_rx().serialize_constructor('inputPeerSelf', {}))
                entity = self.entities.get(("user", chat_id))
                if entity is not None:
                    access_hash = access_hash or entity.get("access_hash", 0)
                    self._entity_touch(("user", chat_id))
                if not access_hash:
                    raise ValueError('user peer requires a non-zero access_hash')
                return bytes(_require_rx().serialize_constructor('inputPeerUser', {'user_id': chat_id, 'access_hash': int(access_hash)}))
            raw = -chat_id
            if raw > 1000000000000:
                channel_id = raw - 1000000000000
                entity = self.entities.get(("chat", channel_id))
                if entity is not None:
                    access_hash = access_hash or entity.get("access_hash", 0)
                    self._entity_touch(("chat", channel_id))
                if not access_hash:
                    raise ValueError('channel peer requires a non-zero access_hash')
                return bytes(_require_rx().serialize_constructor('inputPeerChannel', {'channel_id': channel_id, 'access_hash': int(access_hash)}))
            return bytes(_require_rx().serialize_constructor('inputPeerChat', {'chat_id': raw}))
        return bytes(_require_rx().serialize_constructor('inputPeerSelf', {}))

    async def resolve_peer(self, value: Any) -> bytes:
        if isinstance(value, (bytes, bytearray, memoryview)):
            return bytes(cast(Sequence[int], value))
        obj = cast(dict[str, Any], value) if isinstance(value, dict) else {"chat_id": value}
        chat_id = obj.get("chat_id") or obj.get("peer")
        if isinstance(chat_id, str) and not chat_id.lstrip("-").isdigit() and chat_id not in {"self", "me"}:
            username = chat_id.lstrip("@").casefold()
            entity = self.entity_usernames.get(username)
            if entity is None:
                result = await self.call("contacts.resolveUsername", username=username, api_id=self.api_id)
                self._ingest_entities(result.get("result", result))
                entity = self.entity_usernames.get(username)
            if entity is None:
                raise ValueError('username resolution returned no entity')
        if isinstance(chat_id, int) and chat_id > 0 and chat_id != getattr(self, "self_id", None):
            entity = self.entities.get(("user", chat_id))
            if entity is None:
                refreshed = await self.call(
                    "messages.getDialogs",
                    limit=100,
                    offset_date=0,
                    offset_id=0,
                    offset_peer={"_": "inputPeerEmpty"},
                    hash=0,
                )
                self._ingest_entities(refreshed.get("result", refreshed))
                entity = self.entities.get(("user", chat_id))
            if entity is not None:
                obj = dict(obj)
                obj["access_hash"] = obj.get("access_hash") or entity.get("access_hash", 0)
        return self._resolve_peer(obj)

    async def refresh_channel_hash(self, chat_id: int) -> bool:
        if chat_id >= -1000000000000:
            return False
        channel_id = -1000000000000 - int(chat_id)
        try:
            result = await self._rpc_call("channels.getChannels", id=[{"_": "inputChannel", "channel_id": channel_id, "access_hash": 0}])
        except Exception:
            return False
        body = result.get("result", result)
        if not isinstance(body, dict):
            return False
        self._ingest_entities(cast(dict[str, Any], body))
        entity = self.entities.get(("chat", channel_id))
        return bool(isinstance(entity, dict) and entity.get("access_hash"))

    def _resolve_channel(self, obj:dict[str,Any])->bytes:
        chat_id = obj.get('chat_id') or obj.get('channel')
        access_hash = obj.get('access_hash', 0)
        if isinstance(chat_id, bytes):
            return chat_id
        if isinstance(chat_id, int):
            if chat_id < 0:
                raw = -chat_id
                if raw > 1000000000000:
                    channel_id = raw - 1000000000000
                else:
                    channel_id = raw
            else:
                channel_id = chat_id
            return bytes(_require_rx().serialize_constructor('inputChannel', {'channel_id': channel_id, 'access_hash': int(access_hash)}))
        raise ValueError('channel peer requires an integer channel_id and a non-zero access_hash')

    def _resolve_user(self, obj:dict[str,Any])->bytes:
        user_id = obj.get('user_id')
        access_hash = obj.get('access_hash', 0)
        if user_id is None or (isinstance(user_id, str) and user_id in ('self', 'me')):
            return bytes(_require_rx().serialize_constructor('inputUserSelf', {}))
        if isinstance(user_id, bytes):
            return user_id
        return bytes(_require_rx().serialize_constructor('inputUser', {'user_id': int(user_id), 'access_hash': int(access_hash)}))

    def _wrap_init_query(self, api_id:int, query:bytes)->bytes:
        if rx is None: raise RuntimeError('rx (goygram.ext) is not available')
        inner = bytes(_require_rx().serialize_method('initConnection', {
            'api_id': api_id,
            'device_model': self.device_model or 'Unknown',
            'system_version': self.system_version or 'Unknown',
            'app_version': self.app_version or '1.0',
            'system_lang_code': self.system_lang_code,
            'lang_pack': self.lang_pack,
            'lang_code': self.lang_code,
            'query': query,
        }))
        return bytes(_require_rx().serialize_method('invokeWithLayer', {
            'layer': self.layer,
            'query': inner,
        }))

    def _norm_act(self, name:str)->str:
        return mtname(name)

    def _takeout_encode(self, v: Any) -> Any:
        if isinstance(v, (list, tuple)):
            return [self._takeout_encode(item) for item in cast(Sequence[object], v)]
        if isinstance(v, dict):
            return {k: self._takeout_encode(x) for k, x in cast(dict[str, object], v).items()}
        if isinstance(v, memoryview):
            return bytes(cast(Sequence[int], v))
        return v

    def _body_fields(self, act: str, obj: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        data: dict[str, Any] = {}
        for k, v in obj.items():
            if k == 'act' or v is None:
                continue
            data[k] = self._takeout_encode(v) if isinstance(v, (dict, list, tuple, memoryview)) else v
        tl_name = self._norm_act(act)
        if tl_name == "auth.sendCode" and "settings" not in data:
            data["settings"] = {"_": "codeSettings", "flags": 0}
        return tl_name, data

    def _build_body(self, act: str, obj: dict[str, Any]) -> bytes:
        tl_name, data = self._body_fields(act, obj)
        return _require_rx().serialize_method(tl_name, data)

    def _parse_new_message(self, data:bytes|dict[str,Any])->dict[str,Any]|None:
        try:
            decoded = data if isinstance(data, dict) else _require_rx().deserialize_constructor(data)
            if not isinstance(decoded, dict):
                return None
            kind = decoded.get("_")
            if kind in {"updateNewMessage", "updateNewChannelMessage", "updateEditMessage", "updateEditChannelMessage"}:
                decoded = cast(dict[str, Any], decoded.get("message", {}))
                kind = decoded.get("_")
            is_out = bool(decoded.get("out"))
            self_id = getattr(self, "self_id", 0) or 0
            if kind == "updateShortSentMessage":
                return {
                    "kind": "msg", "msg_id": decoded["id"], "chat_id": decoded.get("chat_id", self_id),
                    "from_id": self_id, "text": decoded.get("message", ""),
                    "is_me": True, "media": decoded.get("media"), "reply_to": decoded.get("reply_to"),
                }
            if kind == "updateShortMessage":
                peer_id = decoded.get("user_id")
                is_out = is_out or bool(int(decoded.get("flags") or 0) & 2)
                return {
                    "kind": "msg", "msg_id": decoded["id"], "chat_id": peer_id,
                    "from_id": self_id if is_out else peer_id, "text": decoded.get("message", ""),
                    "is_me": is_out or peer_id == self_id,
                }
            if kind == "updateShortChatMessage":
                chat_id = decoded.get("chat_id")
                if not isinstance(chat_id, (int, str)):
                    return None
                return {
                    "kind": "msg", "msg_id": decoded["id"], "chat_id": -int(chat_id),
                    "from_id": self_id if is_out else decoded.get("from_id"), "text": decoded.get("message", ""),
                    "is_me": is_out or decoded.get("from_id") == self_id,
                }
            if kind == "message":
                peer = decoded.get("peer_id", {})
                peer_kind = peer.get("_")
                peer_id = peer.get("user_id") if peer_kind == "peerUser" else peer.get("chat_id") if peer_kind == "peerChat" else peer.get("channel_id")
                if peer_id is None:
                    return None
                chat_id = int(peer_id) if peer_kind == "peerUser" else -int(peer_id) if peer_kind == "peerChat" else -1000000000000 - int(peer_id)
                from_peer: dict[str, int] | int | None = decoded.get("from_id")
                if isinstance(from_peer, dict):
                    from_id = from_peer.get("user_id")
                else:
                    from_id = from_peer if isinstance(from_peer, int) else None
                is_out = is_out or from_id == self_id or (peer_kind == "peerUser" and int(peer_id) == self_id)
                if from_peer is None and peer_kind == "peerUser" and not is_out:
                    from_id = int(peer_id)
                return {
                    "kind": "msg", "msg_id": decoded["id"], "chat_id": chat_id,
                    "from_id": self_id if is_out else from_id, "text": decoded.get("message", ""),
                    "is_me": is_out, "media": decoded.get("media"), "reply_to": decoded.get("reply_to"),
                }
        except Exception:
            pass
        return None

    def _annotate_short_sent(self, value: Any, chat_id: int | str | None, message_text: str | None) -> None:
        if isinstance(value, list):
            for item in cast(Sequence[object], value):
                self._annotate_short_sent(item, chat_id, message_text)
            return
        if not isinstance(value, dict):
            return
        value = cast(dict[str, Any], value)
        if value.get("_") == "updateShortSentMessage":
            if chat_id is not None:
                value["chat_id"] = chat_id
            if message_text is not None:
                value["message"] = message_text
        for item in value.values():
            self._annotate_short_sent(item, chat_id, message_text)

    async def upload_file(self, source: Any, *, file_name: str | None = None, part_size: int = 524288, progress: Any = None, concurrency: int = 4) -> dict[str, Any]:
        if part_size < 1024 or part_size > 524288 or part_size % 1024:
            raise ValueError("part_size must be a multiple of 1024 between 1024 and 524288")
        if not 1 <= concurrency <= 16:
            raise ValueError("concurrency must be between 1 and 16")
        close_source = False
        if isinstance(source, (str, os.PathLike)):
            path = Path(os.fsdecode(cast("str | os.PathLike[str] | os.PathLike[bytes]", source)))
            handle = path.open("rb")
            close_source = True
            file_name = file_name or path.name
        else:
            handle = source
            file_name = file_name or "file"
        file_id = secrets.randbits(63)
        parts = 0
        md5 = hashlib.new("md5")
        total_size = 0
        if isinstance(source, (str, os.PathLike)):
            try:
                total_size = Path(os.fsdecode(cast("str | os.PathLike[str] | os.PathLike[bytes]", source))).stat().st_size
            except OSError:
                total_size = 0
        sent = 0
        pending: set[asyncio.Task[int]] = set()

        async def upload_part(index: int, chunk: bytes) -> int:
            result = await self.call("upload.saveFilePart", file_id=file_id, file_part=index, bytes=chunk)
            if result.get("ok") is False or result.get("result") is False or result.get("result") == {"_": "boolFalse"}:
                raise RuntimeError("upload.saveFilePart failed")
            return len(chunk)

        async def report_progress(size: int) -> None:
            nonlocal sent
            sent += size
            if progress is not None:
                if inspect.iscoroutinefunction(progress):
                    await progress(sent, total_size or sent)
                else:
                    progress(sent, total_size or sent)

        async def collect_ready() -> None:
            ready, _ = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for task in ready:
                size = task.result()
                pending.remove(task)
                await report_progress(size)

        try:
            while True:
                if len(pending) >= concurrency:
                    await collect_ready()
                chunk = handle.read(part_size)
                if not chunk:
                    break
                md5.update(chunk)
                if concurrency == 1:
                    await report_progress(await upload_part(parts, chunk))
                else:
                    pending.add(asyncio.create_task(upload_part(parts, chunk)))
                parts += 1
            while pending:
                await collect_ready()
        finally:
            if pending:
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
            if close_source:
                handle.close()
        return {"id": file_id, "parts": parts, "name": file_name, "md5": md5.hexdigest()}

    async def refresh_file_reference(self, source: Any, location: dict[str, Any]) -> dict[str, Any]:
        document: dict[str, Any] | None = None
        if isinstance(source, dict):
            source = cast(dict[str, Any], source)
            document = source.get("document") if isinstance(source.get("document"), dict) else source
            if document is not None and document.get("_") != "document":
                media: dict[str, Any] | None = source.get("media")
                document = media.get("document") if isinstance(media, dict) else None
        if not isinstance(document, dict) or not isinstance(document.get("id"), int):
            raise FileReferenceExpiredError(400, "file reference expired and source is unknown")
        src_value: dict[str, Any] = cast(dict[str, Any], source) if isinstance(source, dict) else {}
        origin_value = src_value.get("message")
        origin: dict[str, Any] | None = cast(dict[str, Any], origin_value) if isinstance(origin_value, dict) else None
        if origin is None or origin.get("msg_id") is None:
            raise FileReferenceExpiredError(400, "file reference refresh requires the message origin")
        peer = await self.resolve_peer(origin.get("peer"))
        decoded = _require_rx().deserialize_constructor(peer)
        ids: list[dict[str, Any]] = [{"_": "inputMessageID", "id": int(origin["msg_id"])}]
        if isinstance(decoded, dict) and decoded.get("_") == "inputPeerChannel":
            result = await self.call("channels.getMessages", channel={**decoded, "_": "inputChannel"}, id=ids)
        else:
            result = await self.call("messages.getMessages", id=ids)
        body: dict[str, Any] = cast(dict[str, Any], result.get("result")) if isinstance(result.get("result"), dict) else result
        messages: list[dict[str, Any] | None] | None = body.get("messages")
        fresh: dict[str, Any] | None = messages[0] if isinstance(messages, list) and messages else None
        fresh_media_value = fresh.get("media") if isinstance(fresh, dict) else None
        fresh_media: dict[str, Any] | None = cast(dict[str, Any], fresh_media_value) if isinstance(fresh_media_value, dict) else None
        fresh_doc_value = fresh_media.get("document") if isinstance(fresh_media, dict) else None
        doc: dict[str, Any] | None = cast(dict[str, Any], fresh_doc_value) if isinstance(fresh_doc_value, dict) else None
        if doc is not None and doc.get("id") == document.get("id") and isinstance(doc.get("file_reference"), (bytes, bytearray)):
            self._ingest_entities(body)
            updated = dict(location)
            updated["file_reference"] = bytes(doc["file_reference"])
            return updated
        raise FileReferenceExpiredError(400, "file reference refresh returned no document")

    async def download_file(self, location: Any, destination: Any, *, offset: int = 0, limit: int = 524288, progress: Any = None, media_source: Any = None) -> int:
        if limit < 1024 or limit > 524288 or limit % 1024:
            raise ValueError("limit must be a multiple of 1024 between 1024 and 524288")
        close_target = False
        temp_path: Path | None = None
        if isinstance(destination, (str, os.PathLike)):
            target = Path(os.fsdecode(cast("str | os.PathLike[str] | os.PathLike[bytes]", destination)))
            target.parent.mkdir(parents=True, exist_ok=True)
            handle = tempfile.NamedTemporaryFile(dir=target.parent, delete=False)
            temp_path = Path(handle.name)
            close_target = True
        else:
            target = None
            handle = destination
        total = 0
        reference_refresh_attempted = False
        refresh_source = media_source
        try:
            while True:
                try:
                    response = await self.call("upload.getFile", location=location, offset=offset + total, limit=limit)
                except FileReferenceExpiredError:
                    if reference_refresh_attempted or refresh_source is None:
                        raise
                    reference_refresh_attempted = True
                    location = await self.refresh_file_reference(refresh_source, location)
                    continue
                body: dict[str, Any] = cast(dict[str, Any], response.get("result")) if isinstance(response.get("result"), dict) else response
                payload = body.get("bytes")
                if isinstance(payload, str):
                    try:
                        payload = bytes.fromhex(payload)
                    except ValueError:
                        payload = None
                if not isinstance(payload, (bytes, bytearray)):
                    raise RuntimeError("upload.getFile returned no bytes")
                chunk = bytes(payload)
                if not chunk:
                    break
                handle.write(chunk)
                total += len(chunk)
                if progress is not None:
                    if inspect.iscoroutinefunction(progress):
                        await progress(total, 0)
                    else:
                        progress(total, 0)
                if len(chunk) < limit:
                    break
        except BaseException:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
            raise
        finally:
            if close_target:
                handle.close()
        if temp_path is not None and target is not None:
            os.chmod(temp_path, 0o600)
            os.replace(temp_path, target)
        return total

    async def send_container(self, calls:list[tuple[str,dict[str,Any]]])->int:
        await self.ensure_auth_key()
        if rx is None:
            raise RuntimeError('rx (goygram.ext._ext) is not available; cannot encrypt')
        loop = asyncio.get_running_loop()
        sub_ids:list[int] = []
        saved_objs:list[dict[str,Any]] = []
        bodies:list[bytes] = []
        for act, kw in calls:
            obj:dict[str,Any] = {'act': act}
            obj.update({k: v for k, v in kw.items() if v is not None})
            sub_id = self.msg_ids.next()
            fut:asyncio.Future[dict[str,Any]] = loop.create_future()
            self.pending[sub_id] = (fut, obj)
            sub_ids.append(sub_id)
            saved_objs.append(obj)
        for obj in saved_objs:
            body = self._build_body(obj.get('act', ''), obj)
            bodies.append(body)
        seq_list:list[int] = []
        for _ in bodies:
            self.seq += 1
            seq_list.append(self.seq * 2 - 1)
        container_body = build_msg_container([(sid, seq, body) for sid, seq, body in zip(sub_ids, seq_list, bodies)])
        api_id = None
        for _, kw in calls:
            if kw.get('api_id'):
                api_id = int(kw['api_id'])
                break
        if api_id is None:
            api_id = self.api_id
        if api_id is not None:
            self.api_id = int(api_id)
        if not self._init_done and self.api_id:
            container_body = self._wrap_init_query(self.api_id, container_body)
            self._init_done = True
        self.seq += 1
        outer_seq_no = self.seq * 2 - 1
        container_msg_id = self.msg_ids.next()
        auth_key = self.auth_key
        writer = self.wr
        if auth_key is None or writer is None:
            raise ConnectionClosedError("MTProto transport is not ready")
        pkt = self._pack_encrypted(auth_key, container_msg_id, outer_seq_no, container_body)
        log.debug('[TX] container packet sent, message_count=%s', len(sub_ids))
        writer.write(pkt)
        await writer.drain()
        self.pending[container_msg_id] = {'type': 'container', 'msg_ids': sub_ids}
        self._pending_containers.add(container_msg_id)
        return container_msg_id

    def _pack_encrypted(self, auth_key: bytes, msg_id: int, seq_no: int, body: bytes) -> bytes:
        padding_len = 12 + (-(32 + len(body) + 12) % 16)
        padding = secrets.token_bytes(padding_len)
        return _require_rx().mtproto_seal(auth_key, self._authorization_key_id(auth_key), self.server_salt, self.session_id, msg_id, seq_no, body, padding)

    async def _resend_container(self, container_msg_id:int, saved_objs:list[dict[str,Any]], sub_msg_ids:list[int])->None:
        try:
            await self.ensure_auth_key()
            if rx is None:
                raise RuntimeError('rx (goygram.ext._ext) is not available; cannot encrypt')
            bodies:list[bytes] = []
            for obj in saved_objs:
                body = self._build_body(obj.get('act', ''), obj)
                bodies.append(body)
            seq_list:list[int] = []
            for _ in bodies:
                self.seq += 1
                seq_list.append(self.seq * 2 - 1)
            container_body = build_msg_container([(sid, seq, body) for sid, seq, body in zip(sub_msg_ids, seq_list, bodies)])
            if not self._init_done and self.api_id:
                container_body = self._wrap_init_query(self.api_id, container_body)
                self._init_done = True
            self.seq += 1
            outer_seq_no = self.seq * 2 - 1
            auth_key = self.auth_key
            writer = self.wr
            if auth_key is None or writer is None:
                raise ConnectionClosedError("MTProto transport is not ready")
            pkt = self._pack_encrypted(auth_key, container_msg_id, outer_seq_no, container_body)
            log.debug('[TX] resend container msg_ids=%s', sub_msg_ids)
            writer.write(pkt)
            await writer.drain()
        except Exception as e:
            log.error('Resend container failed for container_msg_id=%s: %r', container_msg_id, e)
            self.pending.pop(container_msg_id, None)
            self._pending_containers.discard(container_msg_id)
            for sub_id in sub_msg_ids:
                entry = self.pending.pop(sub_id, None)
                if entry is None:
                    continue
                if isinstance(entry, tuple):
                    fut = entry[0]
                    if not fut.done():
                        fut.set_exception(e)

    async def _resend(self, msg_id:int, obj:dict[str,Any])->None:
        try:
            await self.send(obj, req_msg_id=msg_id)
        except Exception as e:
            log.error('Resend failed for msg_id=%s: %r', msg_id, e)
            entry = self.pending.pop(msg_id, None)
            if isinstance(entry, tuple):
                fut = entry[0]
                if not fut.done():
                    fut.set_exception(e)

    async def send(self, obj:dict[str,Any], req_msg_id:int|None=None)->int:
        await self.ensure_auth_key()
        if rx is None: raise RuntimeError('rx (goygram.ext._ext) is not available; cannot encrypt')
        act = obj.get('act', '')
        if not isinstance(act, str):
            raise TypeError("act must be a string")
        api_id = obj.get('api_id') or self.api_id
        if api_id is not None:
            self.api_id = int(api_id)
        is_ack = act == "msgs_ack"
        if not is_ack and self._init_done:
            auth_key = self.auth_key
            writer = self.wr
            if auth_key is None or writer is None:
                raise ConnectionClosedError("MTProto transport is not ready")
            method, fields = self._body_fields(act, obj)
            msg_id = req_msg_id if req_msg_id is not None else self.msg_ids.next()
            pkt = _require_rx().mtproto_seal_rpc(auth_key, self._authorization_key_id(auth_key), self.server_salt, self.session_id, msg_id, self.seq * 2 + 1, method, fields, secrets.token_bytes(27))
            self.seq += 1
            log.debug("[TX] >>> %s bytes", len(pkt))
            writer.write(pkt)
            await writer.drain()
            return msg_id
        body = bytes(_require_rx().serialize_constructor("msgs_ack", {"msg_ids": obj["msg_ids"]})) if is_ack else self._build_body(act, obj)
        if not is_ack and not self._init_done and self.api_id:
            body = self._wrap_init_query(self.api_id, body)
            self._init_done = True
        msg_id=req_msg_id if req_msg_id is not None else self.msg_ids.next()
        seq_no = self.seq * 2
        if not is_ack:
            seq_no += 1
            self.seq += 1
        auth_key = self.auth_key
        writer = self.wr
        if auth_key is None or writer is None:
            raise ConnectionClosedError("MTProto transport is not ready")
        pkt = self._pack_encrypted(auth_key, msg_id, seq_no, body)
        log.debug("[TX] >>> %s bytes", len(pkt))
        writer.write(pkt); await writer.drain()
        return msg_id

    async def close(self)->None:
        self.stop_ev.set()
        task = self.reader_task
        keepalive = self._keepalive_task
        if keepalive is not None:
            keepalive.cancel()
            await asyncio.gather(keepalive, return_exceptions=True)
            self._keepalive_task = None
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if task is not asyncio.current_task():
            self.reader_task = None
        self._flush_cursor()
        writer = self.wr
        self.wr = None; self.rd = None
        self.buf.clear()
        self._pending_acks.clear()
        self.auth_ready.clear()
        for entry in self.pending.values():
            if isinstance(entry, tuple):
                future = entry[0]
                if not future.done():
                    future.cancel()
        self.pending.clear()
        self._pending_containers.clear()
        self._retry_msg_ids.clear()
        self._key_id_source = None
        self._key_id_value = b""
        if writer is not None:
            writer.close()
            with suppress(Exception):
                await writer.wait_closed()
        if hasattr(self, "_dc_senders"):
            senders = list(self._dc_senders.values())
            self._dc_senders.clear()
            await asyncio.gather(*(sender.close() for sender in senders), return_exceptions=True)

    async def ensure_reader(self) -> None:
        task = self.reader_task
        if task is not None and not task.done():
            return
        async with self._reader_lock:
            if self.reader_task is None or self.reader_task.done():
                self.stop_ev.clear()
                self.reader_task = asyncio.create_task(self.spin(), name="goygram-mt-reader")

    async def start(self) -> None:
        if self.auth_key is None:
            await self.ensure_auth_key()
        await self.ensure_reader()

    async def _rpc_call(self, act:str, **kw:Any)->dict[str,Any]:
        if self.auth_key is None:
            await self.ensure_auth_key()
        await self.ensure_reader()
        loop = asyncio.get_running_loop()
        fut:asyncio.Future[dict[str,Any]] = loop.create_future()
        req_msg_id = self.msg_ids.next()
        dispatch_chat_id = kw.pop("_dispatch_chat_id", None)
        dispatch_message_text = kw.pop("_dispatch_message_text", None)
        obj = kw
        obj['act'] = act
        self.pending[req_msg_id] = (fut, obj, dispatch_chat_id, dispatch_message_text)
        try:
            await self.send(obj, req_msg_id=req_msg_id)
            timer = loop.call_later(_RPC_TIMEOUT, _expire_rpc, fut)
            try:
                return await fut
            finally:
                timer.cancel()
        except TimeoutError:
            raise TimeoutError(f"no response for act={act} msg_id={req_msg_id}")
        finally:
            pending_id = self._retry_msg_ids.pop(fut, req_msg_id)
            pending_entry = self.pending.get(pending_id)
            if isinstance(pending_entry, tuple) and pending_entry[0] is fut:
                self.pending.pop(pending_id, None)
            if not fut.done():
                fut.cancel()

    async def _auth_check_password_flow(self, password:str, api_id:int)->dict[str,Any]:
        state = await self._rpc_call('account.getPassword')
        if not state.get("ok", True):
            return state
        if not state.get("has_password"):
            return {"ok": False, "error": "PASSWORD_NOT_ENABLED", "error_message": "PASSWORD_NOT_ENABLED"}
        algo = state.get("current_algo")
        srp_b = state.get("srp_B")
        srp_id = state.get("srp_id")
        if not isinstance(algo, dict) or not isinstance(srp_b, (bytes, bytearray)) or srp_id is None:
            return {"ok": False, "error": "INVALID_PASSWORD_STATE", "error_message": "INVALID_PASSWORD_STATE"}
        try:
            srp_id, a_pub, m1 = _compute_password_check(state, password)
        except Exception as exc:
            import traceback; traceback.print_exc()
            return {"ok": False, "error": "PASSWORD_SRP_BUILD_FAILED", "error_message": str(exc)}
        from goygram.protocol.tl_core import u32, i64, tl_bytes
        srp = u32(0xd27ff082) + i64(srp_id) + tl_bytes(a_pub) + tl_bytes(m1)
        return await self._rpc_call('auth.checkPassword', password=srp)

    def _check_is_bot(self) -> bool:
        session = getattr(self, "session", None)
        session_data = getattr(session, "data", {}) if isinstance(getattr(session, "data", None), dict) else {}
        if session is not None and getattr(session, "is_bot", False):
            return True
        if getattr(self, "is_bot", False):
            return True
        if bool(session_data.get("is_bot")) or bool(session_data.get("bot_token")) or bool(getattr(self, "bot_token", None)):
            return True
        return False

    async def _open_dc(self, dc_id: int, endpoint: Any) -> "MTNet":
        cached = (self.dc_auth_keys or {}).get(int(dc_id))
        sender = _AuxSender(
            endpoint.host,
            endpoint.port,
            None,
            None,
            proxy=self.proxy_url,
            app_name=self.app_name,
            app_version=self.app_version,
            device_model=self.device_model,
            system_version=self.system_version,
            system_lang_code=self.system_lang_code,
            lang_pack=self.lang_pack,
            lang_code=self.lang_code,
        )
        session = getattr(self, "session", None)
        session_data = getattr(session, "data", {}) if isinstance(getattr(session, "data", None), dict) else {}
        api_id = getattr(self, "api_id", None) or session_data.get("api_id")
        if api_id is not None:
            sender.api_id = int(api_id)
        sender.api_hash = getattr(self, "api_hash", None) or session_data.get("api_hash")
        sender.bot_token = getattr(self, "bot_token", None) or session_data.get("bot_token")
        sender.session = session
        sender.layer = self.layer
        if isinstance(cached, dict) and cached.get("key"):
            sender.auth_key = cached["key"]
            sender.server_salt = cached.get("salt") or b"\x00" * 8
        try:
            await sender.ensure_auth_key()
            await sender.ensure_reader()
            if isinstance(cached, dict) and cached.get("key"):
                return sender
            export = await self.call("auth.exportAuthorization", dc_id=int(dc_id), _on_dc=True)
            body: dict[str, Any] = cast(dict[str, Any], export.get("result")) if isinstance(export.get("result"), dict) else export
            export_id = body.get("id")
            export_bytes = body.get("bytes")
            if isinstance(export_bytes, str):
                try:
                    export_bytes = bytes.fromhex(export_bytes)
                except ValueError:
                    export_bytes = None
            if not isinstance(export_id, int) or not isinstance(export_bytes, (bytes, bytearray)):
                raise RuntimeError("auth.exportAuthorization returned no usable payload")
            await sender.call("auth.importAuthorization", id=int(export_id), bytes=bytes(export_bytes), _on_dc=True)
            if not getattr(self, "dc_auth_keys", None):
                self.dc_auth_keys = {}
            auth_key = sender.auth_key
            if auth_key is None:
                raise RuntimeError("DC authorization produced no auth key")
            self.dc_auth_keys[int(dc_id)] = {"key": auth_key, "salt": sender.server_salt}
            self.entity_cache_dirty = True
        except BaseException:
            with suppress(Exception):
                await sender.close()
            raise
        hook = getattr(self, "entity_flush_hook", None)
        if callable(hook):
            try:
                hook()
            except Exception:
                pass
        return sender

    async def call_dc(self, dc_id: int, act: str, **kw: Any) -> dict[str, Any]:
        from goygram.dc_fetcher import get_dynamic_dc_config, pick_reachable_dc
        dc_id = int(dc_id)
        endpoint = pick_reachable_dc(get_dynamic_dc_config(), preferred_dc=dc_id)
        if endpoint.host == self.host and endpoint.port == self.port:
            return await self.call(act, _on_dc=True, **kw)
        if not hasattr(self, "_dc_senders"):
            self._dc_senders: dict[int, MTNet] = {}
            self._dc_locks: dict[int, asyncio.Lock] = {}
        lock = self._dc_locks.setdefault(dc_id, asyncio.Lock())
        for attempt in range(2):
            async with lock:
                sender = self._dc_senders.get(dc_id)
                if sender is None or getattr(sender, "wr", None) is None:
                    try:
                        sender = await self._open_dc(dc_id, endpoint)
                        self._dc_senders[dc_id] = sender
                    except GoyGramError as exc:
                        kind = _parse_migrate(exc)
                        if kind is not None:
                            if kind[0] == "home" and (kind[1] == self._preferred_dc or (endpoint.host == self.host and endpoint.port == self.port)):
                                return await self.call(act, _on_dc=True, **kw)
                            if kind[0] == "home" and self._check_is_bot():
                                await self._switch_home_dc(kind[1])
                                return await self.call(act, _on_dc=True, **kw)
                            return await self.call_dc(kind[1], act, **kw)
                        raise
            try:
                return await sender.call(act, _on_dc=True, **kw)
            except GoyGramError as exc:
                kind = _parse_migrate(exc)
                if kind is not None:
                    if kind[0] == "home" and (kind[1] == self._preferred_dc or (endpoint.host == self.host and endpoint.port == self.port)):
                        return await self.call(act, _on_dc=True, **kw)
                    if kind[0] == "home" and self._check_is_bot():
                        await self._switch_home_dc(kind[1])
                        return await self.call(act, _on_dc=True, **kw)
                    return await self.call_dc(kind[1], act, **kw)
                if not isinstance(exc, RPCError) or exc.code != 401 or attempt >= 1:
                    raise
            async with lock:
                if self._dc_senders.get(dc_id) is sender:
                    self._dc_senders.pop(dc_id, None)
                    self.dc_auth_keys.pop(dc_id, None)
                    self.entity_cache_dirty = True
                    hook = getattr(self, "entity_flush_hook", None)
                    if callable(hook):
                        try:
                            hook()
                        except Exception:
                            pass
                    await sender.close()
        raise RuntimeError("call_dc failed after retries")

    async def _switch_home_dc(self, dc_id: int) -> None:
        from goygram.dc_fetcher import get_dynamic_dc_config, pick_reachable_dc
        endpoint = pick_reachable_dc(get_dynamic_dc_config(), preferred_dc=int(dc_id))
        if endpoint.host == self.host and endpoint.port == self.port:
            return
        await self.close()
        self.stop_ev.clear()
        self.host, self.port = endpoint.host, endpoint.port
        self._preferred_dc = int(dc_id)
        self.auth_key = None
        self.seq = 0
        self._init_done = False
        self.session_id = secrets.token_bytes(8)
        await self.boot()
        await self.ensure_auth_key()
        await self.ensure_reader()
        if self._check_is_bot():
            session = getattr(self, "session", None)
            session_data = getattr(session, "data", {}) if isinstance(getattr(session, "data", None), dict) else {}
            api_id = getattr(self, "api_id", None) or session_data.get("api_id")
            api_hash = getattr(self, "api_hash", None) or session_data.get("api_hash")
            bot_token = getattr(self, "bot_token", None) or session_data.get("bot_token")
            if api_id and api_hash and bot_token:
                await self.call(
                    "auth.importBotAuthorization",
                    flags=0,
                    api_id=int(api_id),
                    api_hash=str(api_hash),
                    bot_auth_token=str(bot_token),
                    _on_dc=True,
                )
        self._persist_home_dc(dc_id)

    def _persist_home_dc(self, dc_id: int) -> None:
        session = getattr(self, "session", None)
        if session is not None and isinstance(getattr(session, "data", None), dict):
            session.data["dc"] = int(dc_id)
            auth_key: object = self.auth_key
            if auth_key:
                session.data["auth_key"] = self._session_value(auth_key)
            server_salt: object = self.server_salt
            if server_salt:
                session.data["server_salt"] = self._session_value(server_salt)
        hook = getattr(self, "entity_flush_hook", None)
        if callable(hook):
            try:
                hook()
            except Exception:
                pass

    @staticmethod
    def _session_value(value: object) -> object:
        return value.hex() if isinstance(value, (bytes, bytearray)) else value

    async def call(self, act:str, **kw:Any)->dict[str,Any]:
        normalized = self._norm_act(act)
        on_dc = bool(kw.pop("_on_dc", False))
        target_dc = kw.pop("_dc", None)
        if not on_dc:
            if target_dc is None:
                target_dc = _inline_dc(kw)
            if target_dc is not None:
                return await self.call_dc(int(target_dc), act, **kw)
        retry_budget = int(kw.pop("retry", 3))
        dispatch_chat_id = kw.pop("_dispatch_chat_id", None)
        dispatch_message_text = kw.pop("_dispatch_message_text", None)
        takeout_id = kw.pop("takeout_id", None)
        if normalized.startswith("account.initTakeoutSession") or normalized == "invokeWithTakeout":
            takeout_id = None
        if takeout_id is not None:
            from goygram import ext as _ext
            inner = {k: v for k, v in kw.items() if k not in ("_dispatch_chat_id", "_dispatch_message_text")}
            inner = {k: self._takeout_encode(v) for k, v in inner.items()}
            inner_body = bytes(_ext.serialize_method(normalized, inner))
            payload = {"takeout_id": int(takeout_id), "query": inner_body}
            if dispatch_chat_id is not None:
                payload["_dispatch_chat_id"] = dispatch_chat_id
            if dispatch_message_text is not None:
                payload["_dispatch_message_text"] = dispatch_message_text
            return await self._rpc_call("invokeWithTakeout", **payload)
        if normalized.startswith("messages.") and "peer" in kw and not isinstance(kw["peer"], (bytes, bytearray, memoryview, dict)):
            kw = dict(kw)
            kw["peer"] = await self.resolve_peer(kw["peer"])
        if normalized == 'auth.checkPassword' and 'srp_id' not in kw and 'password' in kw and isinstance(kw['password'], str):
            return await self._auth_check_password_flow(kw['password'], int(kw.get('api_id', 0)))
        attempt = 0
        rehash_done = False
        while True:
            try:
                if dispatch_chat_id is not None:
                    kw["_dispatch_chat_id"] = dispatch_chat_id
                if dispatch_message_text is not None:
                    kw["_dispatch_message_text"] = dispatch_message_text
                return await self._rpc_call(act, **kw)
            except FloodWaitError as exc:
                if attempt >= retry_budget:
                    raise
                attempt += 1
                await asyncio.sleep(max(1, min(int(exc.seconds), 300)))
            except ChannelNotFoundError:
                chat_id = _peer_channel_id(kw.get("peer"))
                if rehash_done or on_dc or attempt >= retry_budget or chat_id is None:
                    raise
                if not await self.refresh_channel_hash(chat_id):
                    raise
                rehash_done = True
                attempt += 1
                kw = dict(kw)
                kw["peer"] = await self.resolve_peer(chat_id)
                continue
            except GoyGramError as exc:
                if on_dc or attempt >= retry_budget:
                    raise
                kind = _parse_migrate(exc)
                if kind is None:
                    raise
                attempt += 1
                kw.pop("_dispatch_chat_id", None)
                kw.pop("_dispatch_message_text", None)
                if kind[0] == "home":
                    await self._switch_home_dc(kind[1])
                    continue
                return await self.call_dc(kind[1], act, **kw)

    async def _connect(self) -> None:
        from goygram.dc_fetcher import get_dynamic_dc_config, pick_reachable_dc
        if self._preferred_dc is not None:
            try:
                dc_map = get_dynamic_dc_config()
                selected = pick_reachable_dc(dc_map, preferred_dc=self._preferred_dc)
                self.host, self.port = selected.host, selected.port
            except Exception:
                pass
        self._init_done = False
        self.auth_ready.clear()
        await self.ensure_auth_key()

    async def _keepalive_loop(self) -> None:
        while not self.stop_ev.is_set():
            try:
                await asyncio.sleep(30.0)
                if self.stop_ev.is_set():
                    return
                await self._rpc_call("ping", ping_id=secrets.randbits(63))
            except asyncio.CancelledError:
                raise
            except Exception:
                pass

    def _consume_received(self, packet: bytes) -> None:
        bus = self.bus
        events: list[dict[str, Any]] | None = [] if type(bus) is Bus and bus.q.maxsize <= 0 else None
        previous, self._rx_events = self._rx_events, events
        try:
            self._handle_encrypted_packet(packet)
            if self.buf:
                for _ in range(63):
                    buffered = self.cut(1)
                    if not buffered:
                        break
                    self._handle_encrypted_packet(buffered[0])
        finally:
            self._flush_received_events(bus, previous, events)

    async def _read_native_batch(self) -> None:
        reader = self.rd
        if reader is None:
            raise ConnectionError("MTProto transport is not ready")
        decoder = _require_rx().mtproto_open_frames
        while True:
            if len(self.buf) >= 4 and struct.unpack_from("<I", self.buf)[0] <= len(self.buf) - 4:
                data = bytes(self.buf)
            else:
                raw = await reader.read(65536)
                if not raw:
                    self._log_socket_close()
                    raise ConnectionError("mt socket closed")
                if self.buf:
                    self.buf.extend(raw)
                    data = bytes(self.buf)
                else:
                    data = raw
            key = self.auth_key
            if key is None:
                raise ConnectionError("MTProto auth key is not ready")
            consumed, frames, rejected = decoder(data, key, self._authorization_key_id(key), self.session_id)
            self.buf.clear()
            if consumed < len(data):
                self.buf.extend(memoryview(data)[consumed:])
            if rejected:
                log.warning("MTProto rejected %d invalid packet(s)", rejected)
            if not consumed:
                continue
            self._deliver_native_frames(frames)
            return

    def _deliver_native_frames(self, frames: list[tuple[int, int, int | None, bool, bytes]]) -> None:
        bus = self.bus
        events: list[dict[str, Any]] | None = [] if type(bus) is Bus and bus.q.maxsize <= 0 else None
        previous, self._rx_events = self._rx_events, events
        try:
            for message_id, seq, request_id, qr_prefix, body in frames:
                if request_id is None:
                    self._consume_message(body, message_id, seq)
                elif self._track_message(message_id, seq, 0xf35c6d01):
                    if qr_prefix or b"\x91\xe6\x4f\x56" in body:
                        self.qr_update_ev.set()
                    self._finish_rpc(request_id, body)
        finally:
            self._flush_received_events(bus, previous, events)

    def _flush_received_events(self, bus: Any, previous: list[dict[str, Any]] | None, events: list[dict[str, Any]] | None) -> None:
        self._rx_events = previous
        if events:
            if previous is not None:
                previous.extend(events)
            else:
                try:
                    for event in events:
                        bus.q.put_nowait({"src": "mt", "data": event})
                except asyncio.QueueShutDown:
                    pass

    async def spin(self) -> None:
        await self.auth_ready.wait()
        self._keepalive_task = asyncio.create_task(self._keepalive_loop(), name="goygram-mt-keepalive")
        backoff = 1.0
        max_backoff = 60.0
        while not self.stop_ev.is_set():
            try:
                await self._read_native_batch()
                while self._pending_acks:
                    msg_ids = list(self._pending_acks)[:8192]
                    await self.send({"act": "msgs_ack", "msg_ids": msg_ids})
                    self._pending_acks.difference_update(msg_ids)
                backoff = 1.0
            except ConnectionError as exc:
                log.error("MTProto connection lost (%s, buffered=%d, pending=%d), reconnecting in %.1fs", type(exc).__name__, len(self.buf), len(self.pending), backoff)
                for entry in self.pending.values():
                    if isinstance(entry, tuple):
                        fut = entry[0]
                        if not fut.done():
                            fut.set_exception(ConnectionClosedError("MTProto connection lost"))
                        try:
                            fut.exception()
                        except (asyncio.CancelledError, asyncio.InvalidStateError):
                            pass
                self.pending.clear()
                self._pending_containers.clear()
                self._retry_msg_ids.clear()
                try:
                    if self.wr:
                        self.wr.close()
                except Exception:
                    pass
                self.wr = None
                self.rd = None
                self.buf.clear()
                await asyncio.sleep(backoff)
                if self.stop_ev.is_set():
                    break
                try:
                    await self._connect()
                    backoff = 1.0
                    asyncio.create_task(self._post_reconnect_recovery())
                except Exception as e:
                    log.error("MTProto reconnect failed: %r", e)
                    backoff = min(backoff * 2, max_backoff)
                    continue
            except Exception as exc:
                log.debug("MTProto packet handling failed: %s", type(exc).__name__)
                await asyncio.sleep(0.1)


class _AuxSender(MTNet):
    def _dispatch_update(self, update: Any) -> None:
        return

    def _dispatch_updates(self, result: Any) -> None:
        return

    async def _post_reconnect_recovery(self) -> None:
        return
