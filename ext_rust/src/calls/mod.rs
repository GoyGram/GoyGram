#![allow(dead_code)]

use pyo3::prelude::*;
use pyo3::types::PyModule;

pub(crate) mod conference;
pub(crate) mod dtls;
pub(crate) mod engine;
pub(crate) mod media;
pub(crate) mod rtp;
pub(crate) mod srtp;
pub(crate) mod stun;

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<engine::_CallSession>()?;
    m.add_class::<engine::_RtmpPublisher>()?;
    m.add_class::<engine::_OggOpusReader>()?;
    m.add_class::<engine::_OggOpusWriter>()?;
    m.add_class::<engine::_IvfReader>()?;
    m.add_class::<engine::_IvfWriter>()?;
    m.add_class::<engine::_OpusCodec>()?;
    m.add_function(wrap_pyfunction!(engine::call_dh_prepare, m)?)?;
    m.add_function(wrap_pyfunction!(engine::call_dh_accept, m)?)?;
    m.add_function(wrap_pyfunction!(engine::call_dh_confirm, m)?)?;
    m.add_function(wrap_pyfunction!(engine::call_signaling_encrypt, m)?)?;
    m.add_function(wrap_pyfunction!(engine::call_signaling_decrypt, m)?)?;
    m.add_function(wrap_pyfunction!(engine::call_emojis, m)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::conference::ConferenceState;
    use super::dtls::DtlsPeer;
    use super::media::{split_annex_b_nals, IvfReader, IvfWriter, OggOpusReader, OggOpusWriter};
    use super::rtp::{
        build_rtcp_nack, packetize_h264, packetize_opus, packetize_vp8, packetize_vp9,
        parse_rtcp_nack, parse_rtp_header, H264Depacketizer, JitterBuffer, RtxBuffer,
        Vp8Depacketizer, Vp9Depacketizer,
    };
    use super::srtp::{
        call_emoji_fingerprint, open_call_signaling, seal_call_signaling, SrtpContext, SrtpProfile,
    };
    use super::stun::{
        build_binding_request, build_binding_response, is_stun, parse_stun, STUN_BINDING_REQUEST,
        STUN_BINDING_RESPONSE,
    };
    use std::net::SocketAddr;

    #[test]
    fn stun_request_response_roundtrip() {
        let tx = [7u8; 12];
        let mut req = Vec::new();
        build_binding_request(
            tx,
            Some("r:l"),
            Some("secretpwd"),
            12345,
            true,
            99,
            true,
            &mut req,
        );
        assert!(is_stun(&req));
        let parsed = parse_stun(&req, Some(b"secretpwd")).unwrap();
        assert_eq!(parsed.msg_type, STUN_BINDING_REQUEST);
        assert_eq!(parsed.tx_id, tx);
        assert!(parsed.use_candidate);
        assert_eq!(parsed.priority, Some(12345));

        let peer: SocketAddr = "127.0.0.1:45678".parse().unwrap();
        let mut resp = Vec::new();
        build_binding_response(tx, peer, Some("secretpwd"), &mut resp);
        let parsed_r = parse_stun(&resp, Some(b"secretpwd")).unwrap();
        assert_eq!(parsed_r.msg_type, STUN_BINDING_RESPONSE);
        assert_eq!(parsed_r.xor_mapped_addr, Some(peer));
    }

    #[test]
    fn dtls_full_handshake_and_srtp_roundtrip() {
        let mut server = DtlsPeer::new_server(None).unwrap();
        let server_fp = server.local_fingerprint().to_owned();
        let mut client = DtlsPeer::new_client(Some(&server_fp)).unwrap();

        let mut c2s = client.start().unwrap();
        let mut s2c = Vec::new();
        for _ in 0..16 {
            for pkt in c2s.drain(..) {
                s2c.extend(server.handle_packet(&pkt).unwrap());
            }
            for pkt in s2c.drain(..) {
                c2s.extend(client.handle_packet(&pkt).unwrap());
            }
            if client.is_established() && server.is_established() {
                break;
            }
        }
        assert!(client.is_established());
        assert!(server.is_established());
        assert_eq!(client.peer_fingerprint(), Some(server_fp.as_str()));

        let ck = client.take_srtp_keys().unwrap();
        let sk = server.take_srtp_keys().unwrap();
        assert_eq!(ck.client_key, sk.client_key);
        assert_eq!(ck.server_key, sk.server_key);
        assert_eq!(ck.client_salt, sk.client_salt);
        assert_eq!(ck.server_salt, sk.server_salt);

        let mut tx = SrtpContext::new(ck.profile, &ck.client_key, &ck.client_salt).unwrap();
        let mut rx = SrtpContext::new(sk.profile, &sk.client_key, &sk.client_salt).unwrap();
        let mut seq = 1u16;
        let mut rtp = Vec::new();
        packetize_opus(b"hello-opus-frame", 111, true, &mut seq, 960, 42, &mut rtp);
        let orig = rtp.clone();
        tx.protect_rtp_in_place(&mut rtp).unwrap();
        assert_ne!(rtp, orig);
        let replay = rtp.clone();
        rx.unprotect_rtp_in_place(&mut rtp).unwrap();
        assert_eq!(rtp, orig);
        let mut replay_buf = replay;
        assert!(rx.unprotect_rtp_in_place(&mut replay_buf).is_err());

        for profile in [SrtpProfile::Aes128CmHmacSha1_80, SrtpProfile::AeadAes128Gcm] {
            let key = [0x11u8; 16];
            let salt_len = match profile {
                SrtpProfile::Aes128CmHmacSha1_80 => 14,
                SrtpProfile::AeadAes128Gcm => 12,
            };
            let salt = vec![0x22u8; salt_len];
            let mut a = SrtpContext::new(profile, &key, &salt).unwrap();
            let mut b = SrtpContext::new(profile, &key, &salt).unwrap();
            let mut p = orig.clone();
            a.protect_rtp_in_place(&mut p).unwrap();
            b.unprotect_rtp_in_place(&mut p).unwrap();
            assert_eq!(p, orig);
        }
    }

    #[test]
    fn signaling_crypto_and_emojis() {
        let key: [u8; 256] = std::array::from_fn(|i| (i as u8).wrapping_mul(37).wrapping_add(11));
        let g_a: [u8; 256] = std::array::from_fn(|i| (i as u8).wrapping_mul(53).wrapping_add(7));
        let e1 = call_emoji_fingerprint(&key, &g_a);
        let e2 = call_emoji_fingerprint(&key, &g_a);
        assert_eq!(e1, e2);
        let enc = seal_call_signaling(&key, true, b"{\"type\":\"offer\"}").unwrap();
        let dec = open_call_signaling(&key, true, &enc).unwrap();
        assert_eq!(dec, b"{\"type\":\"offer\"}");
        assert!(open_call_signaling(&key, false, &enc).is_err());
    }

    #[test]
    fn rtp_video_codecs_jitter_and_nack() {
        let mut seq = 10u16;
        let big_nal = vec![0x65u8; 3200];
        let mut annex_b = vec![0, 0, 0, 1];
        annex_b.extend_from_slice(&big_nal);
        let nals = split_annex_b_nals(&annex_b);
        assert_eq!(nals.len(), 1);
        let mut pkts = Vec::new();
        packetize_h264(&nals, 1100, 102, &mut seq, 90000, 7, &mut pkts);
        assert!(pkts.len() >= 3);

        let mut dep = H264Depacketizer::new();
        let mut reassembled = None;
        for p in &pkts {
            let h = parse_rtp_header(p).unwrap();
            if let Some(f) = dep.push(&p[h.header_len..], h.marker) {
                reassembled = Some(f);
            }
        }
        assert_eq!(reassembled.unwrap(), annex_b);

        let mut vp8_pkts = Vec::new();
        let vp8_frame = vec![0x33u8; 2500];
        packetize_vp8(&vp8_frame, 1100, 96, &mut seq, 93000, 7, &mut vp8_pkts);
        let mut vp8_dep = Vp8Depacketizer::new();
        let mut vp8_out = None;
        for p in &vp8_pkts {
            let h = parse_rtp_header(p).unwrap();
            if let Some(f) = vp8_dep.push(&p[h.header_len..], h.marker) {
                vp8_out = Some(f);
            }
        }
        assert_eq!(vp8_out.unwrap(), vp8_frame);

        let mut vp9_pkts = Vec::new();
        let vp9_frame = vec![0x44u8; 2500];
        packetize_vp9(&vp9_frame, 1100, 98, &mut seq, 96000, 7, &mut vp9_pkts);
        let mut vp9_dep = Vp9Depacketizer::new();
        let mut vp9_out = None;
        for p in &vp9_pkts {
            let h = parse_rtp_header(p).unwrap();
            if let Some(f) = vp9_dep.push(&p[h.header_len..], h.marker) {
                vp9_out = Some(f);
            }
        }
        assert_eq!(vp9_out.unwrap(), vp9_frame);

        let mut jb = JitterBuffer::new();
        let mut rtx = RtxBuffer::new();
        for p in &pkts {
            let h = parse_rtp_header(p).unwrap();
            rtx.store(h.seq, p);
        }
        let h0 = parse_rtp_header(&pkts[0]).unwrap();
        let h2 = parse_rtp_header(&pkts[2]).unwrap();
        jb.push(&h0, &pkts[0][h0.header_len..]);
        jb.push(&h2, &pkts[2][h2.header_len..]);
        assert!(jb.pop().is_some());
        assert!(jb.pop().is_none());
        let mut missing = Vec::new();
        jb.missing_seqs(&mut missing);
        assert_eq!(missing, vec![h0.seq.wrapping_add(1)]);
        let mut nack = Vec::new();
        build_rtcp_nack(1, 7, &missing, &mut nack);
        assert_eq!(parse_rtcp_nack(&nack), Some((7, missing.clone())));
        assert!(rtx.get(missing[0]).is_some());
    }

    #[test]
    fn ogg_ivf_and_conference_roundtrip() {
        let mut w = OggOpusWriter::new(2);
        w.write_packet(b"opus-frame-1", 960).unwrap();
        w.write_packet(b"opus-frame-2", 960).unwrap();
        let bytes = w.finish();
        let mut r = OggOpusReader::from_slice(&bytes).unwrap();
        assert_eq!(r.channels(), 2);
        assert_eq!(r.next_packet().unwrap(), b"opus-frame-1");
        assert_eq!(r.next_packet().unwrap(), b"opus-frame-2");
        assert!(r.next_packet().is_none());

        let mut iw = IvfWriter::new(*b"VP80", 640, 480, 30, 1);
        iw.write_frame(0, b"keyframe-data").unwrap();
        iw.write_frame(1, b"delta-frame").unwrap();
        let ibytes = iw.finish();
        let mut ir = IvfReader::from_slice(&ibytes).unwrap();
        assert_eq!(ir.width(), 640);
        assert_eq!(ir.height(), 480);
        assert_eq!(ir.next_frame().unwrap(), (0, b"keyframe-data".to_vec()));
        assert_eq!(ir.next_frame().unwrap(), (1, b"delta-frame".to_vec()));

        let mut a = ConferenceState::new([0x99u8; 32]);
        let mut b = ConferenceState::new([0x99u8; 32]);
        let blk = ConferenceState::encode_block(&[0u8; 32], 1, &[101, 202]);
        assert_eq!(a.apply_chain_block(0, &blk).unwrap(), 1);
        assert_eq!(b.apply_chain_block(0, &blk).unwrap(), 1);
        assert_eq!(a.epoch_fingerprint(), b.epoch_fingerprint());
        let mut sealed = Vec::new();
        let mut opened = Vec::new();
        a.seal_frame(101, b"conference-opus", &mut sealed).unwrap();
        b.open_frame(101, &sealed, &mut opened).unwrap();
        assert_eq!(opened, b"conference-opus");
    }
}
