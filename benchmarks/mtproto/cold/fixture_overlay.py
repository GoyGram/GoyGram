import json
import sys
from pathlib import Path

gtg = Path(sys.argv[1]).resolve()
here = Path(__file__).resolve().parent
original = gtg / "internal/bootstrap/fake.go"
fixed = here / "fake.go"
text = original.read_text()
needle = "if err != nil || constructor != constructorPQInnerDataDC {"
assert text.count(needle) == 1
text = text.replace(needle, "if err != nil || (constructor != constructorPQInnerDataDC && constructor != 0x83c95aec) {")
needle = "var temporary [32]byte"
assert text.count(needle) == 1
text = text.replace(needle, """if inner, err := fakeRSALegacyPad(candidate); err == nil {
        clear(candidate)
        return inner, nil
    }
    """ + needle)
text += """
func fakeRSALegacyPad(candidate []byte) ([]byte, error) {
    if candidate[0] != 0 {
        return nil, ErrFake
    }
    in := decoder{data: candidate[21:]}
    constructor, err := in.u32()
    if err != nil || constructor != 0x83c95aec {
        return nil, ErrFake
    }
    for i := 0; i < 3; i++ {
        if _, err := in.bytes(256); err != nil {
            return nil, ErrFake
        }
    }
    if _, err := in.fixed(64); err != nil {
        return nil, ErrFake
    }
    inner := candidate[21:len(candidate)-in.remaining()]
    hash := sha1.Sum(inner)
    if subtle.ConstantTimeCompare(hash[:], candidate[1:21]) != 1 {
        return nil, ErrFake
    }
    return bytes.Clone(inner), nil
}
"""
def transform(before, after):
    global text
    assert text.count(before) == 1, before
    text = text.replace(before, after)

transform("Handshake          bool", "Handshake          bool\n    ReplyDelay time.Duration")
transform("func (x *FakeServer) replyPlain(connection *Connection, body []byte) error {",
          "func (x *FakeServer) replyPlain(connection *Connection, body []byte) error {\n time.Sleep(x.config.ReplyDelay)")
transform("func (x *FakeServer) send(connection *Connection, session [8]byte, body []byte) error {",
          "func (x *FakeServer) send(connection *Connection, session [8]byte, body []byte) error {\n time.Sleep(x.config.ReplyDelay)")

transform("big.NewInt(1000003), big.NewInt(1000033)", "big.NewInt(1229739323), big.NewInt(1402015859)")


standard_dh_prime = "C71CAEB9C6B1C9048E6C522F70F13F73980D40238E3E21C14934D037563D930F48198A0AA7C14058229493D22530F4DBFA336F6E0AC925139543AED44CCE7C3720FD51F69458705AC68CD4FE6B6B13ABDC9746512969328454F18FAF8C595F642477FE96BB2A941D5BCD1D4AC8CC49880708FA9B378E3C4F3A9060BEE67CF9A4A4A695811051907E162753B56B0F6B410DBA74D8A84B2A14B3144E0EF1284754FD17ED950D5965B4B9DD46582DB1178D169C6BC465B0D6FF9CA3928FEF5B9AE4E418FC15E83EBEA0F87FA9FF5EED70050DED2849F47BF959D956850CE929851F0D8115F635B105EE2E4E15D04B2454BF6F4FADF034B10403119CD8E3B92FCC5B"
needle = next(line for line in text.splitlines() if line.startswith("const fakeDHPrimeHex = "))
transform(needle, f'const fakeDHPrimeHex = "{standard_dh_prime}"')
transform("base := []byte{2}", "base := []byte{3}")
transform("dhInner.i32(2)", "dhInner.i32(3)")

fixed.write_text(text)
(here / "overlay.json").write_text(json.dumps({"Replace": {str(original): str(fixed), str(gtg / "cmd/g35cold/main.go"): str(here / "main.go")}}))
