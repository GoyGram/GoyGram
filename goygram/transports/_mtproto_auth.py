from __future__ import annotations

import secrets
from collections.abc import Awaitable, Callable, Mapping
from hashlib import sha1
from time import monotonic_ns
from typing import Protocol

from goygram.protocol.tl_core import MTCodec, Reader, kdf, rsa_pad_encrypt


class AuthCrypto(Protocol):
    def mtproto_factor_pq(self, pq: int) -> tuple[int, int]: ...
    def mtproto_dh_exchange(self, modulus: bytes, peer: bytes, generator: int) -> tuple[bytes, bytes]: ...
    def aes_ige_enc(self, data: bytes, key: bytes, iv: bytes) -> bytes: ...
    def aes_ige_dec(self, data: bytes, key: bytes, iv: bytes) -> bytes: ...


TELEGRAM_RSA_KEYS: dict[int, int] = {
    847625836280919973: int(
        "22081946531037833540524260580660774032207476521197121128740358761486364763467087828766873972338019078976854986531076484772771735399701424566177039926855356719497736439289455286277202113900509554266057302466528985253648318314129246825219640197356165626774276930672688973278712614800066037531599375044750753580126415613086372604312320014358994394131667022861767539879232149461579922316489532682165746762569651763794500923643656753278887871955676253526661694459370047843286685859688756429293184148202379356802488805862746046071921830921840273062124571073336369210703400985851431491295910187179045081526826572515473914151"
    ),
    1562291298945373506: int(
        "23978758553106631992002580305620005835060400692492410830911253690968985161770919571023213268734637655796435779238577529598157303153929847488434262037216243092374262144086701552588446162198373312512977891135864544907383666560742498178155572733831904785232310227644261688873841336264291123806158164086416723396618993440700301670694812377102225720438542027067699276781356881649272759102712053106917756470596037969358935162126553921536961079884698448464480018715128825516337818216719699963463996161433765618041475321701550049005950467552064133935768219696743607832667385715968297285043180567281391541729832333512747963903"
    ),
    -5859577972006586033: int(
        "22718646979021445086805300267873836551952264292680929983215333222894263271262525404635917732844879510479026727119219632282263022986926715926905675829369119276087034208478103497496557160062032769614235480480336458978483235018994623019124956728706285653879392359295937777480998285327855536342942377483433941973435757959758939732133845114873967169906896837881767555178893700532356888631557478214225236142802178882405660867509208028117895779092487773043163348085906022471454630364430126878252139917614178636934412103623869072904053827933244809215364242885476208852061471203189128281292392955960922615335169478055469443233"
    ),
    6491968696586960280: int(
        "24037766801008650742980770419085067708599000106468359115503808361335510549334399420739246345211161442047800836519033544747025851693968269285475039555231773313724462564908666239840898204833183290939296455776367417572678362602041185421910456164281750840651140599266716366431221860463163678044675384797103831824697137394559208723253047225996994374103488753637228569081911062604259973219466527532055001206549020539767836549715548081391829906556645384762696840019083743214331245456023666332360278739093925808884746079174665122518196162846505196334513910135812480878181576802670132412681595747104670774040613733524133809153"
    ),
    -4344800451088585951: int(
        "24403446649145068056824081744112065346446136066297307473868293895086332508101251964919587745984311372853053253457835208829824428441874946556659953519213382748319518214765985662663680818277989736779506318868003755216402538945900388706898101286548187286716959100102939636333452457308619454821845196109544157601096359148241435922125602449263164512290854366930013825808102403072317738266383237191313714482187326643144603633877219028262697593882410403273959074350849923041765639673335775605842311578109726403165298875058941765362622936097839775380070572921007586266115476975819175319995527916042178582540628652481530373407"
    ),
    -7306692244673891685: int(
        "25081407810410225030931722734886059247598515157516470397242545867550116598436968553551465554653745201634977779380884774534457386795922003815072071558370597290368737862981871277312823942822144802509055492512145589734772907225259038113414940384446493111736999668652848440655603157665903721517224934142301456312994547591626081517162758808439979745328030376796953660042629868902013177751703385501412640560275067171555763725421377065095231095517201241069856888933358280729674273422117201596511978645878544308102076746465468955910659145532699238576978901011112475698963666091510778777356966351191806495199073754705289253783"
    ),
    -5738946642031285640: int(
        "22347337644621997830323797217583448833849627595286505527328214795712874535417149457567295215523199212899872122674023936713124024124676488204889357563104452250187725437815819680799441376434162907889288526863223004380906766451781702435861040049293189979755757428366240570457372226323943522935844086838355728767565415115131238950994049041950699006558441163206523696546297006014416576123345545601004508537089192869558480948139679182328810531942418921113328804749485349441503927570568778905918696883174575510385552845625481490900659718413892216221539684717773483326240872061786759868040623935592404144262688161923519030977"
    ),
    8205599988028290019: int(
        "24573455207957565047870011785254215390918912369814947541785386299516827003508659346069416840622922416779652050319196701077275060353178142796963682024347858398319926119639265555410256455471016400261630917813337515247954638555325280392998950756512879748873422896798579889820248358636937659872379948616822902110696986481638776226860777480684653756042166610633513404129518040549077551227082262066602286208338952016035637334787564972991208252928951876463555456715923743181359826124083963758009484867346318483872552977652588089928761806897223231500970500186019991032176060579816348322451864584743414550721639495547636008351"
    ),
}


_DH_G_QUADRATIC: dict[int, tuple[int, tuple[int, ...]]] = {
    2: (8, (7,)),
    3: (3, (2,)),
    5: (5, (1, 4)),
    6: (24, (19, 23)),
    7: (7, (3, 5, 6)),
}

_TELEGRAM_DH_PRIME = int(
    "c71caeb9c6b1c9048e6c522f70f13f73980d40238e3e21c14934d037563d930f"
    "48198a0aa7c14058229493d22530f4dbfa336f6e0ac925139543aed44cce7c37"
    "20fd51f69458705ac68cd4fe6b6b13abdc9746512969328454f18faf8c595f64"
    "2477fe96bb2a941d5bcd1d4ac8cc49880708fa9b378e3c4f3a9060bee67cf9a4"
    "a4a695811051907e162753b56b0f6b410dba74d8a84b2a14b3144e0ef1284754"
    "fd17ed950d5965b4b9dd46582db1178d169c6bc465b0d6ff9ca3928fef5b9ae4"
    "e418fc15e83ebea0f87fa9ff5eed70050ded2849f47bf959d956850ce929851f"
    "0d8115f635b105ee2e4e15d04b2454bf6f4fadf034b10403119cd8e3b92fcc5b",
    16,
)


def _is_prime(n: int, rounds: int = 15) -> bool:
    if n < 2:
        return False
    for small in (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37):
        if n % small == 0:
            return n == small
    d = n - 1
    s = 0
    while d % 2 == 0:
        d //= 2
        s += 1
    witnesses = [2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37]
    witnesses += [secrets.randbelow(n - 3) + 2 for _ in range(rounds)]
    for witness in witnesses:
        x = pow(witness, d, n)
        if x in (1, n - 1):
            continue
        for _ in range(s - 1):
            x = x * x % n
            if x == n - 1:
                break
        else:
            return False
    return True


def _check_dh_prime(dh_prime: int) -> None:
    if not 2**2047 < dh_prime < 2**2048:
        raise RuntimeError("dh_prime is not a 2048-bit number")
    if dh_prime == _TELEGRAM_DH_PRIME:
        return
    if not _is_prime(dh_prime):
        raise RuntimeError("dh_prime is not prime")
    if not _is_prime((dh_prime - 1) // 2):
        raise RuntimeError("dh_prime is not a safe prime")


def _check_dh_g(dh_prime: int, g: int) -> None:
    if not 2 <= g <= 7:
        raise RuntimeError(f"dh g out of range: {g}")
    rule = _DH_G_QUADRATIC.get(g)
    if rule is not None and dh_prime % rule[0] not in rule[1]:
        raise RuntimeError(f"dh g={g} is not a quadratic residue mod dh_prime")


def validate_dh_group(modulus: int, generator: int) -> None:
    _check_dh_g(modulus, generator)
    _check_dh_prime(modulus)


def _new_nonce_hash(new_nonce: bytes, auth_key: bytes, number: int) -> bytes:
    return sha1(new_nonce + bytes([number]) + sha1(auth_key).digest()[:8]).digest()[4:20]


def _xor(a: bytes, b: bytes) -> bytes:
    return bytes(i ^ j for i, j in zip(a, b))


def _read_unencrypted_body(packet: bytes) -> bytes:
    reader = Reader(packet)
    reader.take(16)
    return reader.take(reader.i32())


async def exchange_auth_key(
    invoke: Callable[[bytes], Awaitable[bytes]],
    crypto: AuthCrypto,
    rsa_keys: Mapping[int, int],
    *,
    on_server_time: Callable[[int], None] | None = None,
) -> tuple[bytes, bytes]:
    nonce = secrets.token_bytes(16)
    codec = MTCodec()
    res_pq = Reader(_read_unencrypted_body(await invoke(codec.req_pq_multi(nonce))))
    constructor = res_pq.u32()
    if constructor != 0x05162463:
        raise RuntimeError(f"unexpected resPQ cid={constructor:x}")
    if res_pq.take(16) != nonce:
        raise RuntimeError("nonce mismatch")
    server_nonce = res_pq.take(16)
    pq = res_pq.tl_bytes()
    if not 1 <= len(pq) <= 8:
        raise RuntimeError("invalid resPQ size")
    if res_pq.u32() != 0x1CB5C415:
        raise RuntimeError("invalid resPQ fingerprints vector")
    count = res_pq.i32()
    if not 0 <= count <= (len(res_pq.b) - res_pq.p) // 8:
        raise RuntimeError("invalid resPQ fingerprint count")
    fingerprints = [res_pq.i64() for _ in range(count)]
    fingerprint = next((value for value in fingerprints if value in rsa_keys), None)
    if fingerprint is None:
        raise RuntimeError(f"no known Telegram RSA key fingerprint in resPQ: {fingerprints!r}")

    p, q = crypto.mtproto_factor_pq(int.from_bytes(pq, "big"))
    p_bytes, q_bytes = p.to_bytes(4, "big"), q.to_bytes(4, "big")
    new_nonce = secrets.token_bytes(32)
    inner = codec.p_q_inner_data(
        pq=pq, p=p_bytes, q=q_bytes, nonce=nonce, server_nonce=server_nonce, new_nonce=new_nonce
    )
    request = codec.req_dh_params(
        nonce=nonce,
        server_nonce=server_nonce,
        p=p_bytes,
        q=q_bytes,
        fp=fingerprint,
        encrypted_data=rsa_pad_encrypt(inner, rsa_keys[fingerprint], 65537),
    )
    dh_packet = await invoke(request)
    received_at = monotonic_ns()
    dh = Reader(_read_unencrypted_body(dh_packet))
    constructor = dh.u32()
    if constructor != 0xD0E8075C:
        raise RuntimeError(f"unexpected dh params cid={constructor:x}")
    if dh.take(16) != nonce or dh.take(16) != server_nonce:
        raise RuntimeError("dh params nonce mismatch")
    temp_key, temp_iv = kdf(new_nonce, server_nonce)
    decrypted = crypto.aes_ige_dec(dh.tl_bytes(), temp_key, temp_iv)
    answer = decrypted[20:]
    response = Reader(answer)
    constructor = response.u32()
    if constructor != 0xB5890DBA:
        raise RuntimeError(f"unexpected server_DH_inner_data cid={constructor:#010x}")
    if response.take(16) != nonce or response.take(16) != server_nonce:
        raise RuntimeError("server_DH_inner_data nonce mismatch")
    generator = response.i32()
    modulus = int.from_bytes(response.tl_bytes(), "big")
    peer = int.from_bytes(response.tl_bytes(), "big")
    server_time = response.i32()
    if len(answer) - response.p > 15:
        raise RuntimeError("invalid server DH padding length")
    if sha1(answer[: response.p]).digest() != decrypted[:20]:
        raise RuntimeError("server_DH_inner_data hash mismatch")
    _check_dh_prime(modulus)
    _check_dh_g(modulus, generator)
    if peer >= modulus:
        raise RuntimeError("g_a is not within (1, dh_prime - 1)")
    modulus_bytes, peer_bytes = modulus.to_bytes(256, "big"), peer.to_bytes(256, "big")

    retry_id = 0
    for _ in range(2):
        public, key = crypto.mtproto_dh_exchange(modulus_bytes, peer_bytes, generator)
        inner = codec.client_dh_inner(nonce=nonce, server_nonce=server_nonce, retry_id=retry_id, g_b=public)
        payload = sha1(inner).digest() + inner
        padding_size = -len(payload) % 16
        if padding_size:
            payload += secrets.token_bytes(padding_size)
        request = codec.set_client_dh_params(
            nonce=nonce,
            server_nonce=server_nonce,
            encrypted_data=crypto.aes_ige_enc(payload, temp_key, temp_iv),
        )
        confirmation = Reader(_read_unencrypted_body(await invoke(request)))
        constructor = confirmation.u32()
        number = {0x3BCBF734: 1, 0x46DC1FB9: 2, 0xA69DAE02: 3}.get(constructor)
        if number is None:
            raise RuntimeError(f"dh_gen not ok: {constructor:x}")
        if confirmation.take(16) != nonce or confirmation.take(16) != server_nonce:
            raise RuntimeError("dh_gen nonce mismatch")
        if confirmation.take(16) != _new_nonce_hash(new_nonce, key, number):
            raise RuntimeError(f"dh_gen new_nonce_hash{number} mismatch")
        if number == 3:
            raise RuntimeError("dh_gen_fail: server rejected the DH exchange")
        if number == 1:
            if on_server_time is not None and server_time > 0:
                elapsed = (monotonic_ns() - received_at) * (1 << 32) // 1_000_000_000
                on_server_time((server_time << 32) + elapsed)
            return key, _xor(new_nonce[:8], server_nonce[:8])
        retry_id = int.from_bytes(sha1(key).digest()[:8], "little", signed=True)
    raise RuntimeError("dh_gen retry limit reached")
