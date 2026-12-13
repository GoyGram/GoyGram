pub(crate) fn is_rtp_or_rtcp(packet: &[u8]) -> bool {
    !packet.is_empty() && (128..=191).contains(&packet[0])
}

pub(crate) fn is_rtcp(packet: &[u8]) -> bool {
    packet.len() >= 2 && (128..=191).contains(&packet[0]) && (192..=223).contains(&packet[1])
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct RtpHeader {
    pub payload_type: u8,
    pub marker: bool,
    pub seq: u16,
    pub timestamp: u32,
    pub ssrc: u32,
    pub header_len: usize,
}

pub(crate) fn parse_rtp_header(pkt: &[u8]) -> Result<RtpHeader, &'static str> {
    if pkt.len() < 12 {
        return Err("RTP packet too short");
    }
    if (pkt[0] >> 6) != 2 {
        return Err("unsupported RTP version");
    }
    let cc = (pkt[0] & 0x0F) as usize;
    let has_ext = (pkt[0] & 0x10) != 0;
    let mut header_len = 12 + cc * 4;
    if header_len > pkt.len() {
        return Err("truncated RTP CSRC list");
    }
    if has_ext {
        if header_len + 4 > pkt.len() {
            return Err("truncated RTP extension header");
        }
        let ext_words = u16::from_be_bytes([pkt[header_len + 2], pkt[header_len + 3]]) as usize;
        header_len += 4 + ext_words * 4;
        if header_len > pkt.len() {
            return Err("truncated RTP extension payload");
        }
    }
    let marker = (pkt[1] & 0x80) != 0;
    let payload_type = pkt[1] & 0x7F;
    let seq = u16::from_be_bytes([pkt[2], pkt[3]]);
    let timestamp = u32::from_be_bytes([pkt[4], pkt[5], pkt[6], pkt[7]]);
    let ssrc = u32::from_be_bytes([pkt[8], pkt[9], pkt[10], pkt[11]]);
    Ok(RtpHeader {
        payload_type,
        marker,
        seq,
        timestamp,
        ssrc,
        header_len,
    })
}

pub(crate) fn write_rtp_packet(
    out: &mut Vec<u8>,
    pt: u8,
    marker: bool,
    seq: u16,
    ts: u32,
    ssrc: u32,
    payload: &[u8],
) {
    out.clear();
    out.reserve(12 + payload.len());
    out.push(0x80);
    out.push((if marker { 0x80 } else { 0x00 }) | (pt & 0x7F));
    out.extend_from_slice(&seq.to_be_bytes());
    out.extend_from_slice(&ts.to_be_bytes());
    out.extend_from_slice(&ssrc.to_be_bytes());
    out.extend_from_slice(payload);
}

#[allow(clippy::too_many_arguments)]
pub(crate) fn build_rtcp_rr(
    sender_ssrc: u32,
    media_ssrc: u32,
    fraction_lost: u8,
    cum_lost: u32,
    highest_seq: u32,
    jitter: u32,
    lsr: u32,
    dlsr: u32,
    out: &mut Vec<u8>,
) {
    out.clear();
    out.reserve(32);
    out.push(0x81);
    out.push(201);
    out.extend_from_slice(&7u16.to_be_bytes());
    out.extend_from_slice(&sender_ssrc.to_be_bytes());
    out.extend_from_slice(&media_ssrc.to_be_bytes());
    let lost_word = ((fraction_lost as u32) << 24) | (cum_lost & 0x00FF_FFFF);
    out.extend_from_slice(&lost_word.to_be_bytes());
    out.extend_from_slice(&highest_seq.to_be_bytes());
    out.extend_from_slice(&jitter.to_be_bytes());
    out.extend_from_slice(&lsr.to_be_bytes());
    out.extend_from_slice(&dlsr.to_be_bytes());
}

pub(crate) fn build_rtcp_nack(
    sender_ssrc: u32,
    media_ssrc: u32,
    lost_seqs: &[u16],
    out: &mut Vec<u8>,
) {
    out.clear();
    if lost_seqs.is_empty() {
        return;
    }
    let mut fcis: Vec<(u16, u16)> = Vec::new();
    let mut i = 0usize;
    while i < lost_seqs.len() {
        let pid = lost_seqs[i];
        let mut blp = 0u16;
        i += 1;
        while i < lost_seqs.len() {
            let diff = lost_seqs[i].wrapping_sub(pid);
            if diff >= 1 && diff <= 16 {
                blp |= 1u16 << (diff - 1);
                i += 1;
            } else {
                break;
            }
        }
        fcis.push((pid, blp));
    }
    let length_words = (2 + fcis.len()) as u16;
    out.reserve(12 + fcis.len() * 4);
    out.push(0x81);
    out.push(205);
    out.extend_from_slice(&length_words.to_be_bytes());
    out.extend_from_slice(&sender_ssrc.to_be_bytes());
    out.extend_from_slice(&media_ssrc.to_be_bytes());
    for (pid, blp) in fcis {
        out.extend_from_slice(&pid.to_be_bytes());
        out.extend_from_slice(&blp.to_be_bytes());
    }
}

pub(crate) fn build_rtcp_pli(sender_ssrc: u32, media_ssrc: u32, out: &mut Vec<u8>) {
    out.clear();
    out.reserve(12);
    out.push(0x81);
    out.push(206);
    out.extend_from_slice(&2u16.to_be_bytes());
    out.extend_from_slice(&sender_ssrc.to_be_bytes());
    out.extend_from_slice(&media_ssrc.to_be_bytes());
}

pub(crate) fn parse_rtcp_nack(pkt: &[u8]) -> Option<(u32, Vec<u16>)> {
    let mut pos = 0usize;
    while pos + 4 <= pkt.len() {
        let first = pkt[pos];
        if (first >> 6) != 2 {
            return None;
        }
        let fmt = first & 0x1F;
        let pt = pkt[pos + 1];
        let words = u16::from_be_bytes([pkt[pos + 2], pkt[pos + 3]]) as usize;
        let pkt_len = (words + 1) * 4;
        if pos + pkt_len > pkt.len() {
            return None;
        }
        if pt == 205 && fmt == 1 && pkt_len >= 16 {
            let media_ssrc =
                u32::from_be_bytes([pkt[pos + 8], pkt[pos + 9], pkt[pos + 10], pkt[pos + 11]]);
            let mut seqs = Vec::new();
            let mut p = pos + 12;
            let end = pos + pkt_len;
            while p + 4 <= end {
                let pid = u16::from_be_bytes([pkt[p], pkt[p + 1]]);
                let blp = u16::from_be_bytes([pkt[p + 2], pkt[p + 3]]);
                seqs.push(pid);
                for bit in 0..16u16 {
                    if (blp & (1u16 << bit)) != 0 {
                        seqs.push(pid.wrapping_add(1 + bit));
                    }
                }
                p += 4;
            }
            return Some((media_ssrc, seqs));
        }
        pos += pkt_len;
    }
    None
}

#[inline]
fn seq_lt(a: u16, b: u16) -> bool {
    (b.wrapping_sub(a) as i16) > 0
}

const JB_CAP: usize = 128;
const JB_MASK: usize = JB_CAP - 1;

struct JitterSlot {
    occupied: bool,
    seq: u16,
    timestamp: u32,
    marker: bool,
    payload_type: u8,
    payload: Vec<u8>,
}

impl JitterSlot {
    fn empty() -> Self {
        Self {
            occupied: false,
            seq: 0,
            timestamp: 0,
            marker: false,
            payload_type: 0,
            payload: Vec::new(),
        }
    }
}

#[derive(Debug, Clone)]
pub(crate) struct JitterPacket {
    pub seq: u16,
    pub timestamp: u32,
    pub marker: bool,
    pub payload_type: u8,
    pub payload: Vec<u8>,
}

pub(crate) struct JitterBuffer {
    slots: Box<[JitterSlot; JB_CAP]>,
    initialized: bool,
    next_seq: u16,
    highest_seq: u16,
    count: usize,
}

impl JitterBuffer {
    pub(crate) fn new() -> Self {
        let slots: Vec<JitterSlot> = (0..JB_CAP).map(|_| JitterSlot::empty()).collect();
        let slots: Box<[JitterSlot; JB_CAP]> = slots.into_boxed_slice().try_into().ok().unwrap();
        Self {
            slots,
            initialized: false,
            next_seq: 0,
            highest_seq: 0,
            count: 0,
        }
    }

    pub(crate) fn reset(&mut self) {
        for s in self.slots.iter_mut() {
            s.occupied = false;
            s.payload.clear();
        }
        self.initialized = false;
        self.next_seq = 0;
        self.highest_seq = 0;
        self.count = 0;
    }

    pub(crate) fn len(&self) -> usize {
        self.count
    }

    pub(crate) fn is_empty(&self) -> bool {
        self.count == 0
    }

    pub(crate) fn push(&mut self, hdr: &RtpHeader, payload: &[u8]) -> bool {
        if !self.initialized {
            self.initialized = true;
            self.next_seq = hdr.seq;
            self.highest_seq = hdr.seq;
        } else {
            if seq_lt(hdr.seq, self.next_seq) {
                return false;
            }
            let ahead = hdr.seq.wrapping_sub(self.next_seq) as usize;
            if ahead >= JB_CAP {
                let drop_to = hdr.seq.wrapping_sub((JB_CAP - 1) as u16);
                while seq_lt(self.next_seq, drop_to) {
                    let idx = (self.next_seq as usize) & JB_MASK;
                    if self.slots[idx].occupied && self.slots[idx].seq == self.next_seq {
                        self.slots[idx].occupied = false;
                        self.count = self.count.saturating_sub(1);
                    }
                    self.next_seq = self.next_seq.wrapping_add(1);
                }
            }
            if seq_lt(self.highest_seq, hdr.seq) {
                self.highest_seq = hdr.seq;
            }
        }

        let idx = (hdr.seq as usize) & JB_MASK;
        let slot = &mut self.slots[idx];
        if slot.occupied && slot.seq == hdr.seq {
            return false;
        }
        if !slot.occupied {
            self.count += 1;
        }
        slot.occupied = true;
        slot.seq = hdr.seq;
        slot.timestamp = hdr.timestamp;
        slot.marker = hdr.marker;
        slot.payload_type = hdr.payload_type;
        slot.payload.clear();
        slot.payload.extend_from_slice(payload);
        true
    }

    pub(crate) fn pop(&mut self) -> Option<JitterPacket> {
        if !self.initialized || self.count == 0 {
            return None;
        }
        let idx = (self.next_seq as usize) & JB_MASK;
        let slot = &mut self.slots[idx];
        if !slot.occupied || slot.seq != self.next_seq {
            return None;
        }
        slot.occupied = false;
        self.count -= 1;
        self.next_seq = self.next_seq.wrapping_add(1);
        Some(JitterPacket {
            seq: slot.seq,
            timestamp: slot.timestamp,
            marker: slot.marker,
            payload_type: slot.payload_type,
            payload: slot.payload.clone(),
        })
    }

    pub(crate) fn pop_skip_missing(&mut self) -> Option<JitterPacket> {
        if !self.initialized || self.count == 0 {
            return None;
        }
        let mut guard = 0usize;
        while guard < JB_CAP {
            let idx = (self.next_seq as usize) & JB_MASK;
            let slot = &mut self.slots[idx];
            if slot.occupied && slot.seq == self.next_seq {
                slot.occupied = false;
                self.count -= 1;
                self.next_seq = self.next_seq.wrapping_add(1);
                return Some(JitterPacket {
                    seq: slot.seq,
                    timestamp: slot.timestamp,
                    marker: slot.marker,
                    payload_type: slot.payload_type,
                    payload: slot.payload.clone(),
                });
            }
            self.next_seq = self.next_seq.wrapping_add(1);
            guard += 1;
        }
        None
    }

    pub(crate) fn missing_seqs(&self, out: &mut Vec<u16>) {
        out.clear();
        if !self.initialized || !seq_lt(self.next_seq, self.highest_seq) {
            return;
        }
        let mut s = self.next_seq;
        let mut steps = 0usize;
        while seq_lt(s, self.highest_seq) && steps < JB_CAP {
            let idx = (s as usize) & JB_MASK;
            let slot = &self.slots[idx];
            if !slot.occupied || slot.seq != s {
                out.push(s);
            }
            s = s.wrapping_add(1);
            steps += 1;
        }
    }
}

const RTX_CAP: usize = 256;
const RTX_MASK: usize = RTX_CAP - 1;

struct RtxSlot {
    valid: bool,
    seq: u16,
    packet: Vec<u8>,
}

impl RtxSlot {
    fn empty() -> Self {
        Self {
            valid: false,
            seq: 0,
            packet: Vec::new(),
        }
    }
}

pub(crate) struct RtxBuffer {
    slots: Box<[RtxSlot; RTX_CAP]>,
}

impl RtxBuffer {
    pub(crate) fn new() -> Self {
        let slots: Vec<RtxSlot> = (0..RTX_CAP).map(|_| RtxSlot::empty()).collect();
        let slots: Box<[RtxSlot; RTX_CAP]> = slots.into_boxed_slice().try_into().ok().unwrap();
        Self { slots }
    }

    pub(crate) fn store(&mut self, seq: u16, packet: &[u8]) {
        let slot = &mut self.slots[(seq as usize) & RTX_MASK];
        slot.valid = true;
        slot.seq = seq;
        slot.packet.clear();
        slot.packet.extend_from_slice(packet);
    }

    pub(crate) fn get(&self, seq: u16) -> Option<&[u8]> {
        let slot = &self.slots[(seq as usize) & RTX_MASK];
        if slot.valid && slot.seq == seq {
            Some(slot.packet.as_slice())
        } else {
            None
        }
    }

    pub(crate) fn clear(&mut self) {
        for slot in self.slots.iter_mut() {
            slot.valid = false;
            slot.packet.clear();
        }
    }
}

pub(crate) fn packetize_opus(
    frame: &[u8],
    pt: u8,
    marker: bool,
    seq: &mut u16,
    ts: u32,
    ssrc: u32,
    out: &mut Vec<u8>,
) {
    let s = *seq;
    *seq = seq.wrapping_add(1);
    write_rtp_packet(out, pt, marker, s, ts, ssrc, frame);
}

pub(crate) fn depacketize_opus(rtp_payload: &[u8]) -> &[u8] {
    rtp_payload
}

fn strip_annexb_start_code(nal: &[u8]) -> &[u8] {
    if nal.len() >= 4 && nal[0] == 0 && nal[1] == 0 && nal[2] == 0 && nal[3] == 1 {
        &nal[4..]
    } else if nal.len() >= 3 && nal[0] == 0 && nal[1] == 0 && nal[2] == 1 {
        &nal[3..]
    } else {
        nal
    }
}

pub(crate) fn packetize_h264(
    nals: &[&[u8]],
    mtu: usize,
    pt: u8,
    seq: &mut u16,
    ts: u32,
    ssrc: u32,
    out: &mut Vec<Vec<u8>>,
) {
    out.clear();
    let max_payload = mtu.saturating_sub(12).max(16);
    let total_nals = nals.len();
    for (idx, raw_nal) in nals.iter().enumerate() {
        let nal = strip_annexb_start_code(raw_nal);
        if nal.is_empty() {
            continue;
        }
        let is_last_nal = idx + 1 == total_nals;
        if nal.len() <= max_payload {
            let mut pkt = Vec::with_capacity(12 + nal.len());
            let s = *seq;
            *seq = seq.wrapping_add(1);
            write_rtp_packet(&mut pkt, pt, is_last_nal, s, ts, ssrc, nal);
            out.push(pkt);
        } else {
            let fu_indicator = (nal[0] & 0xE0) | 28;
            let nal_type = nal[0] & 0x1F;
            let body = &nal[1..];
            let chunk_cap = max_payload - 2;
            let num_chunks = body.len().div_ceil(chunk_cap);
            let mut payload_buf = Vec::with_capacity(max_payload);
            for (c_idx, chunk) in body.chunks(chunk_cap).enumerate() {
                let is_first = c_idx == 0;
                let is_last = c_idx + 1 == num_chunks;
                let fu_header = (if is_first { 0x80 } else { 0x00 })
                    | (if is_last { 0x40 } else { 0x00 })
                    | nal_type;
                payload_buf.clear();
                payload_buf.push(fu_indicator);
                payload_buf.push(fu_header);
                payload_buf.extend_from_slice(chunk);
                let mut pkt = Vec::with_capacity(12 + payload_buf.len());
                let s = *seq;
                *seq = seq.wrapping_add(1);
                write_rtp_packet(
                    &mut pkt,
                    pt,
                    is_last_nal && is_last,
                    s,
                    ts,
                    ssrc,
                    &payload_buf,
                );
                out.push(pkt);
            }
        }
    }
}

pub(crate) struct H264Depacketizer {
    frame: Vec<u8>,
    fu_buf: Vec<u8>,
    in_fu: bool,
}

impl H264Depacketizer {
    pub(crate) fn new() -> Self {
        Self {
            frame: Vec::with_capacity(4096),
            fu_buf: Vec::with_capacity(4096),
            in_fu: false,
        }
    }

    pub(crate) fn reset(&mut self) {
        self.frame.clear();
        self.fu_buf.clear();
        self.in_fu = false;
    }

    pub(crate) fn push(&mut self, payload: &[u8], marker: bool) -> Option<Vec<u8>> {
        if payload.is_empty() {
            return None;
        }
        let nal_type = payload[0] & 0x1F;
        match nal_type {
            1..=23 => {
                self.in_fu = false;
                self.fu_buf.clear();
                self.frame.extend_from_slice(&[0, 0, 0, 1]);
                self.frame.extend_from_slice(payload);
            }
            24 => {
                self.in_fu = false;
                self.fu_buf.clear();
                let mut pos = 1usize;
                while pos + 2 <= payload.len() {
                    let size = u16::from_be_bytes([payload[pos], payload[pos + 1]]) as usize;
                    pos += 2;
                    if size == 0 || pos + size > payload.len() {
                        break;
                    }
                    self.frame.extend_from_slice(&[0, 0, 0, 1]);
                    self.frame.extend_from_slice(&payload[pos..pos + size]);
                    pos += size;
                }
            }
            28 => {
                if payload.len() < 2 {
                    self.in_fu = false;
                    self.fu_buf.clear();
                    return None;
                }
                let fu_ind = payload[0];
                let fu_hdr = payload[1];
                let start = (fu_hdr & 0x80) != 0;
                let end = (fu_hdr & 0x40) != 0;
                let orig_nal = (fu_ind & 0xE0) | (fu_hdr & 0x1F);
                if start {
                    self.fu_buf.clear();
                    self.fu_buf.push(orig_nal);
                    self.fu_buf.extend_from_slice(&payload[2..]);
                    self.in_fu = true;
                } else if self.in_fu {
                    self.fu_buf.extend_from_slice(&payload[2..]);
                }
                if end && self.in_fu {
                    self.frame.extend_from_slice(&[0, 0, 0, 1]);
                    self.frame.extend_from_slice(&self.fu_buf);
                    self.fu_buf.clear();
                    self.in_fu = false;
                }
            }
            _ => {}
        }
        if marker && !self.frame.is_empty() {
            let out = self.frame.clone();
            self.frame.clear();
            self.fu_buf.clear();
            self.in_fu = false;
            Some(out)
        } else {
            None
        }
    }
}

pub(crate) fn packetize_vp8(
    frame: &[u8],
    mtu: usize,
    pt: u8,
    seq: &mut u16,
    ts: u32,
    ssrc: u32,
    out: &mut Vec<Vec<u8>>,
) {
    out.clear();
    if frame.is_empty() {
        return;
    }
    let max_payload = mtu.saturating_sub(12).max(16);
    let chunk_cap = max_payload - 1;
    let num_chunks = frame.len().div_ceil(chunk_cap);
    let mut payload_buf = Vec::with_capacity(max_payload);
    for (idx, chunk) in frame.chunks(chunk_cap).enumerate() {
        let is_first = idx == 0;
        let is_last = idx + 1 == num_chunks;
        payload_buf.clear();
        payload_buf.push(if is_first { 0x10 } else { 0x00 });
        payload_buf.extend_from_slice(chunk);
        let mut pkt = Vec::with_capacity(12 + payload_buf.len());
        let s = *seq;
        *seq = seq.wrapping_add(1);
        write_rtp_packet(&mut pkt, pt, is_last, s, ts, ssrc, &payload_buf);
        out.push(pkt);
    }
}

pub(crate) struct Vp8Depacketizer {
    frame: Vec<u8>,
    started: bool,
}

impl Vp8Depacketizer {
    pub(crate) fn new() -> Self {
        Self {
            frame: Vec::with_capacity(4096),
            started: false,
        }
    }

    pub(crate) fn reset(&mut self) {
        self.frame.clear();
        self.started = false;
    }

    pub(crate) fn push(&mut self, payload: &[u8], marker: bool) -> Option<Vec<u8>> {
        if payload.is_empty() {
            return None;
        }
        let b0 = payload[0];
        let x = (b0 & 0x80) != 0;
        let s = (b0 & 0x10) != 0;
        let pid = b0 & 0x07;
        let mut off = 1usize;
        if x {
            if off >= payload.len() {
                return None;
            }
            let ext = payload[off];
            off += 1;
            if (ext & 0x80) != 0 {
                if off >= payload.len() {
                    return None;
                }
                let m = (payload[off] & 0x80) != 0;
                off += if m { 2 } else { 1 };
            }
            if (ext & 0x40) != 0 {
                off += 1;
            }
            if (ext & 0x30) != 0 {
                off += 1;
            }
        }
        if off > payload.len() {
            return None;
        }
        if s && pid == 0 {
            self.frame.clear();
            self.started = true;
        }
        if !self.started {
            return None;
        }
        self.frame.extend_from_slice(&payload[off..]);
        if marker {
            let out = self.frame.clone();
            self.frame.clear();
            self.started = false;
            Some(out)
        } else {
            None
        }
    }
}

pub(crate) fn packetize_vp9(
    frame: &[u8],
    mtu: usize,
    pt: u8,
    seq: &mut u16,
    ts: u32,
    ssrc: u32,
    out: &mut Vec<Vec<u8>>,
) {
    out.clear();
    if frame.is_empty() {
        return;
    }
    let max_payload = mtu.saturating_sub(12).max(16);
    let chunk_cap = max_payload - 1;
    let num_chunks = frame.len().div_ceil(chunk_cap);
    let mut payload_buf = Vec::with_capacity(max_payload);
    for (idx, chunk) in frame.chunks(chunk_cap).enumerate() {
        let is_first = idx == 0;
        let is_last = idx + 1 == num_chunks;
        let desc = (if is_first { 0x08 } else { 0x00 }) | (if is_last { 0x04 } else { 0x00 });
        payload_buf.clear();
        payload_buf.push(desc);
        payload_buf.extend_from_slice(chunk);
        let mut pkt = Vec::with_capacity(12 + payload_buf.len());
        let s = *seq;
        *seq = seq.wrapping_add(1);
        write_rtp_packet(&mut pkt, pt, is_last, s, ts, ssrc, &payload_buf);
        out.push(pkt);
    }
}

pub(crate) struct Vp9Depacketizer {
    frame: Vec<u8>,
    started: bool,
}

impl Vp9Depacketizer {
    pub(crate) fn new() -> Self {
        Self {
            frame: Vec::with_capacity(4096),
            started: false,
        }
    }

    pub(crate) fn reset(&mut self) {
        self.frame.clear();
        self.started = false;
    }

    pub(crate) fn push(&mut self, payload: &[u8], marker: bool) -> Option<Vec<u8>> {
        if payload.is_empty() {
            return None;
        }
        let b0 = payload[0];
        let has_i = (b0 & 0x80) != 0;
        let has_p = (b0 & 0x40) != 0;
        let has_l = (b0 & 0x20) != 0;
        let has_f = (b0 & 0x10) != 0;
        let is_b = (b0 & 0x08) != 0;
        let is_e = (b0 & 0x04) != 0;
        let has_v = (b0 & 0x02) != 0;
        let mut off = 1usize;

        if has_i {
            if off >= payload.len() {
                return None;
            }
            let m = (payload[off] & 0x80) != 0;
            off += if m { 2 } else { 1 };
        }
        if has_l {
            if off >= payload.len() {
                return None;
            }
            off += 1;
            if !has_f {
                off += 1;
            }
        }
        if has_p && has_f {
            let mut n = 1usize;
            while n != 0 {
                if off >= payload.len() {
                    return None;
                }
                let more = (payload[off] & 0x01) != 0;
                off += 1;
                if !more {
                    n = 0;
                }
            }
        }
        if has_v {
            if off >= payload.len() {
                return None;
            }
            let ss = payload[off];
            off += 1;
            let n_s = ((ss >> 5) & 0x07) as usize + 1;
            let y_flag = (ss & 0x10) != 0;
            let g_flag = (ss & 0x08) != 0;
            if y_flag {
                off += n_s * 4;
            }
            if g_flag {
                if off >= payload.len() {
                    return None;
                }
                let n_g = payload[off] as usize;
                off += 1;
                for _ in 0..n_g {
                    if off >= payload.len() {
                        return None;
                    }
                    let r = ((payload[off] >> 2) & 0x03) as usize;
                    off += 1 + r;
                }
            }
        }
        if off > payload.len() {
            return None;
        }
        if is_b {
            self.frame.clear();
            self.started = true;
        }
        if !self.started {
            return None;
        }
        self.frame.extend_from_slice(&payload[off..]);
        if is_e || marker {
            let out = self.frame.clone();
            self.frame.clear();
            self.started = false;
            Some(out)
        } else {
            None
        }
    }
}
