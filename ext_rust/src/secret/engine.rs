use crate::secret::crypto::{
    key_fingerprint, open_e2e_into, seal_e2e_into, visual_fingerprint,
};
use crate::secret::dh::{dh_accept, dh_compute_shared, dh_generate_keypair, validate_dh_group};
use crate::secret::schema::{
    active_schema, decode_to_py, encode_dict, parse_layer_envelope, read_i32, read_i64,
    read_tl_bytes, read_u32, write_layer_envelope_header, write_tl_bytes, ACTION_ABORT_KEY_CID,
    ACTION_ACCEPT_KEY_CID, ACTION_COMMIT_KEY_CID, ACTION_DELETE_CID, ACTION_FLUSH_CID,
    ACTION_NOOP_CID, ACTION_NOTIFY_LAYER_CID, ACTION_READ_CID, ACTION_REQUEST_KEY_CID,
    ACTION_RESEND_CID, ACTION_SCREENSHOT_CID, ACTION_SET_TTL_CID, ACTION_TYPING_CID,
    DECRYPTED_MSG_CID, DECRYPTED_SERVICE_CID, VECTOR_CID,
};
use crate::secret::store::{PersistedChat, PersistedDh, SecretStore};
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};
use std::collections::VecDeque;
use std::path::PathBuf;
use std::time::{SystemTime, UNIX_EPOCH};
use zeroize::Zeroizing;

pub(crate) const STATE_REQUESTED: u8 = 0;
pub(crate) const STATE_WAITING: u8 = 1;
pub(crate) const STATE_READY: u8 = 2;

const DEFAULT_LAYER: u32 = 144;
const REKEY_AGE_SECS: u64 = 7 * 24 * 3600;
const MAX_GAPS: usize = 256;
const OUTBOX_MAX_BYTES: usize = 128 * 1024;
const OUTBOX_MAX_ITEMS: usize = 256;

fn now_secs() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

fn rand_i64() -> Result<i64, &'static str> {
    let mut b = [0u8; 8];
    getrandom::fill(&mut b).map_err(|_| "random generator failed")?;
    Ok(i64::from_le_bytes(b))
}

enum RekeyState {
    Idle,
    Requested {
        exchange_id: i64,
        secret: Box<Zeroizing<[u8; 256]>>,
    },
    Accepted {
        exchange_id: i64,
        new_key: Box<Zeroizing<[u8; 256]>>,
        new_fp: i64,
    },
}

struct ChatEntry {
    chat_id: i32,
    access_hash: i64,
    peer_id: i64,
    is_creator: bool,
    state: u8,
    layer: u32,
    ttl: i32,
    in_seq: i32,
    out_seq: i32,
    key_used: u32,
    key_created_at: u64,
    key_fp: i64,
    key: Zeroizing<[u8; 256]>,
    prev_key_fp: i64,
    prev_key: Option<Box<Zeroizing<[u8; 256]>>>,
    pending_dh_secret: Option<Box<Zeroizing<[u8; 256]>>>,
    pending_g_a: Option<Box<[u8; 256]>>,
    rekey: RekeyState,
    gaps: Vec<(i32, Vec<u8>)>,
}

impl ChatEntry {
    fn to_persisted(&self) -> PersistedChat {
        PersistedChat {
            chat_id: self.chat_id,
            access_hash: self.access_hash,
            peer_id: self.peer_id,
            is_creator: self.is_creator,
            state: self.state,
            layer: self.layer,
            ttl: self.ttl,
            in_seq: self.in_seq,
            out_seq: self.out_seq,
            key_used: self.key_used,
            key_created_at: self.key_created_at,
            key_fp: self.key_fp,
            key: self.key.clone(),
            has_prev_key: self.prev_key.is_some(),
            prev_key_fp: self.prev_key_fp,
            prev_key: self
                .prev_key
                .as_deref()
                .cloned()
                .unwrap_or_else(|| Zeroizing::new([0u8; 256])),
        }
    }

    fn from_persisted(p: PersistedChat) -> Self {
        Self {
            chat_id: p.chat_id,
            access_hash: p.access_hash,
            peer_id: p.peer_id,
            is_creator: p.is_creator,
            state: p.state,
            layer: p.layer,
            ttl: p.ttl,
            in_seq: p.in_seq,
            out_seq: p.out_seq,
            key_used: p.key_used,
            key_created_at: p.key_created_at,
            key_fp: p.key_fp,
            key: p.key,
            prev_key_fp: p.prev_key_fp,
            prev_key: p.has_prev_key.then(|| Box::new(p.prev_key)),
            pending_dh_secret: None,
            pending_g_a: None,
            rekey: RekeyState::Idle,
            gaps: Vec::new(),
        }
    }

    #[inline]
    fn wire_out_seq(&self) -> i32 {
        self.out_seq * 2 + i32::from(self.is_creator)
    }

    #[inline]
    fn wire_in_seq(&self) -> i32 {
        self.in_seq * 2 + i32::from(!self.is_creator)
    }

    #[inline]
    fn expected_in_parity(&self) -> i32 {
        i32::from(!self.is_creator)
    }

    fn clear_prev_key(&mut self) {
        self.prev_key = None;
        self.prev_key_fp = 0;
    }

    fn rotate_key(&mut self, new_key: Zeroizing<[u8; 256]>, new_fp: i64, now: u64) {
        let old = std::mem::replace(&mut self.key, new_key);
        self.prev_key = Some(Box::new(old));
        self.prev_key_fp = std::mem::replace(&mut self.key_fp, new_fp);
        self.key_used = 0;
        self.key_created_at = now;
        self.rekey = RekeyState::Idle;
    }

    fn info_dict(&self, py: Python<'_>) -> PyResult<Py<PyDict>> {
        let d = PyDict::new(py);
        d.set_item("chat_id", self.chat_id)?;
        d.set_item("access_hash", self.access_hash)?;
        d.set_item("peer_id", self.peer_id)?;
        d.set_item("is_creator", self.is_creator)?;
        d.set_item(
            "state",
            match self.state {
                STATE_REQUESTED => "requested",
                STATE_WAITING => "waiting",
                STATE_READY => "ready",
                _ => "discarded",
            },
        )?;
        d.set_item("layer", self.layer)?;
        d.set_item("ttl", self.ttl)?;
        d.set_item("in_seq", self.in_seq)?;
        d.set_item("out_seq", self.out_seq)?;
        d.set_item("key_fingerprint", self.key_fp)?;
        d.set_item("key_used", self.key_used)?;
        Ok(d.unbind())
    }
}

struct OutboxEntry {
    chat_id: i32,
    wire_out_seq: i32,
    random_id: i64,
    is_service: bool,
    packet: Vec<u8>,
}

struct RingOutbox {
    items: VecDeque<OutboxEntry>,
    bytes: usize,
}

impl RingOutbox {
    fn new() -> Self {
        Self {
            items: VecDeque::new(),
            bytes: 0,
        }
    }

    fn push(&mut self, entry: OutboxEntry) {
        if entry.packet.len() > OUTBOX_MAX_BYTES {
            return;
        }
        while self.items.len() >= OUTBOX_MAX_ITEMS
            || self.bytes + entry.packet.len() > OUTBOX_MAX_BYTES
        {
            if let Some(old) = self.items.pop_front() {
                self.bytes -= old.packet.len();
            } else {
                break;
            }
        }
        self.bytes += entry.packet.len();
        self.items.push_back(entry);
    }

    fn range(&self, chat_id: i32, start_seq: i32, end_seq: i32) -> Vec<(i64, bool, Vec<u8>)> {
        let mut res = Vec::new();
        for item in &self.items {
            if item.chat_id == chat_id
                && item.wire_out_seq >= start_seq
                && item.wire_out_seq <= end_seq
            {
                res.push((item.random_id, item.is_service, item.packet.clone()));
            }
        }
        res
    }

    fn remove_chat(&mut self, chat_id: i32) {
        self.items.retain(|item| {
            if item.chat_id == chat_id {
                self.bytes -= item.packet.len();
                false
            } else {
                true
            }
        });
    }
}

pub(crate) struct OutgoingPacket {
    pub(crate) random_id: i64,
    pub(crate) is_service: bool,
    pub(crate) packet: Vec<u8>,
}

#[pyclass(module = "goygram.ext")]
pub(crate) struct _SecretEngine {
    chats: Vec<ChatEntry>,
    dh: Option<PersistedDh>,
    pending_requests: Vec<(u64, Zeroizing<[u8; 256]>)>,
    next_req_token: u64,
    payload_scratch: Vec<u8>,
    crypto_scratch: Vec<u8>,
    outbox: RingOutbox,
    store: Option<SecretStore>,
    rekey_msg_limit: u32,
}

impl _SecretEngine {
    fn find_chat(&self, chat_id: i32) -> Option<usize> {
        self.chats.iter().position(|c| c.chat_id == chat_id)
    }

    fn persist_snapshot(&mut self) -> Result<(), &'static str> {
        let Some(store) = self.store.as_mut() else {
            return Ok(());
        };
        let saved: Vec<PersistedChat> = self
            .chats
            .iter()
            .filter(|c| c.state == STATE_READY || c.state == STATE_WAITING)
            .map(ChatEntry::to_persisted)
            .collect();
        store.save_snapshot(self.dh.as_ref(), &saved)
    }

    fn persist_seq_tick(&mut self, idx: usize) -> Result<(), &'static str> {
        if self.store.is_none() {
            return Ok(());
        }
        let c = &self.chats[idx];
        let compact = self.store.as_mut().unwrap().append_seq_tick(
            c.chat_id,
            c.in_seq,
            c.out_seq,
            c.key_used,
            c.ttl,
            c.layer,
        )?;
        if compact {
            self.persist_snapshot()?;
        }
        Ok(())
    }

    fn seal_service_raw(
        &mut self,
        idx: usize,
        action_bytes: &[u8],
    ) -> Result<OutgoingPacket, &'static str> {
        let random_id = rand_i64()?;
        let (chat_id, layer, in_seq_no, out_seq_no, is_creator, key_fp) = {
            let c = &mut self.chats[idx];
            if c.state != STATE_READY {
                return Err("secret chat is not ready");
            }
            let out_seq_no = c.wire_out_seq();
            let in_seq_no = c.wire_in_seq();
            c.out_seq += 1;
            c.key_used += 1;
            (c.chat_id, c.layer, in_seq_no, out_seq_no, c.is_creator, c.key_fp)
        };
        self.payload_scratch.clear();
        write_layer_envelope_header(&mut self.payload_scratch, layer, in_seq_no, out_seq_no)?;
        self.payload_scratch
            .extend_from_slice(&DECRYPTED_SERVICE_CID.to_le_bytes());
        self.payload_scratch
            .extend_from_slice(&random_id.to_le_bytes());
        self.payload_scratch.extend_from_slice(action_bytes);
        let key = &self.chats[idx].key;
        seal_e2e_into(
            &mut self.crypto_scratch,
            key,
            key_fp,
            is_creator,
            &self.payload_scratch,
        )?;
        let packet = self.crypto_scratch.clone();
        self.outbox.push(OutboxEntry {
            chat_id,
            wire_out_seq: out_seq_no,
            random_id,
            is_service: true,
            packet: packet.clone(),
        });
        Ok(OutgoingPacket {
            random_id,
            is_service: true,
            packet,
        })
    }

    fn maybe_start_rekey(&mut self, idx: usize) -> Result<Option<OutgoingPacket>, &'static str> {
        let now = now_secs();
        let should = {
            let c = &self.chats[idx];
            c.state == STATE_READY
                && matches!(c.rekey, RekeyState::Idle)
                && (c.key_used >= self.rekey_msg_limit
                    || now.saturating_sub(c.key_created_at) >= REKEY_AGE_SECS)
        };
        if !should {
            return Ok(None);
        }
        let Some(dh) = self.dh.as_ref() else {
            return Ok(None);
        };
        let p = dh.p;
        let g = dh.g;
        let (secret, g_a) = dh_generate_keypair(&p, g, &[])?;
        let exchange_id = rand_i64()?;
        self.chats[idx].rekey = RekeyState::Requested {
            exchange_id,
            secret: Box::new(secret),
        };
        let mut action = Vec::with_capacity(276);
        action.extend_from_slice(&ACTION_REQUEST_KEY_CID.to_le_bytes());
        action.extend_from_slice(&exchange_id.to_le_bytes());
        write_tl_bytes(&mut action, &g_a);
        let pkt = self.seal_service_raw(idx, &action)?;
        Ok(Some(pkt))
    }

    fn build_notify_layer(&mut self, idx: usize) -> Result<OutgoingPacket, &'static str> {
        let layer = self.chats[idx].layer;
        let mut action = Vec::with_capacity(8);
        action.extend_from_slice(&ACTION_NOTIFY_LAYER_CID.to_le_bytes());
        action.extend_from_slice(&(layer as i32).to_le_bytes());
        self.seal_service_raw(idx, &action)
    }

    fn build_resend(&mut self, idx: usize, start_seq: i32, end_seq: i32) -> Result<OutgoingPacket, &'static str> {
        let mut action = Vec::with_capacity(12);
        action.extend_from_slice(&ACTION_RESEND_CID.to_le_bytes());
        action.extend_from_slice(&start_seq.to_le_bytes());
        action.extend_from_slice(&end_seq.to_le_bytes());
        self.seal_service_raw(idx, &action)
    }

    fn process_in_order_payload<'py>(
        &mut self,
        py: Python<'py>,
        idx: usize,
        inner_layer: u32,
        inner_body: &[u8],
        date: i32,
        file_obj: &Bound<'py, PyAny>,
        events: &Bound<'py, PyList>,
        replies: &mut Vec<OutgoingPacket>,
    ) -> PyResult<bool> {
        let mut snapshot_needed = false;
        let schema = active_schema();
        if inner_layer >= 46 {
            let capped = inner_layer.min(schema.max_layer);
            if capped > self.chats[idx].layer {
                self.chats[idx].layer = capped;
            }
        }
        let mut pos = 0usize;
        let cid = read_u32(inner_body, &mut pos).map_err(PyValueError::new_err)?;
        if cid == DECRYPTED_SERVICE_CID {
            let random_id = read_i64(inner_body, &mut pos).map_err(PyValueError::new_err)?;
            let action_start = pos;
            let action_cid = read_u32(inner_body, &mut pos).map_err(PyValueError::new_err)?;
            match action_cid {
                ACTION_NOTIFY_LAYER_CID => {
                    let peer_layer = read_i32(inner_body, &mut pos).map_err(PyValueError::new_err)? as u32;
                    if peer_layer >= 46 {
                        self.chats[idx].layer = peer_layer.min(schema.max_layer);
                    }
                }
                ACTION_NOOP_CID => {}
                ACTION_RESEND_CID => {
                    let start_seq = read_i32(inner_body, &mut pos).map_err(PyValueError::new_err)?;
                    let end_seq = read_i32(inner_body, &mut pos).map_err(PyValueError::new_err)?;
                    let chat_id = self.chats[idx].chat_id;
                    for (rid, is_svc, pkt) in self.outbox.range(chat_id, start_seq, end_seq) {
                        replies.push(OutgoingPacket {
                            random_id: rid,
                            is_service: is_svc,
                            packet: pkt,
                        });
                    }
                }
                ACTION_REQUEST_KEY_CID => {
                    let exchange_id = read_i64(inner_body, &mut pos).map_err(PyValueError::new_err)?;
                    let g_a_raw = read_tl_bytes(inner_body, &mut pos).map_err(PyValueError::new_err)?;
                    let g_a: [u8; 256] = g_a_raw
                        .try_into()
                        .map_err(|_| PyValueError::new_err("invalid rekey g_a length"))?;
                    let proceed = match &self.chats[idx].rekey {
                        RekeyState::Idle => true,
                        RekeyState::Requested { exchange_id: my_id, .. } => {
                            if *my_id > exchange_id {
                                self.chats[idx].rekey = RekeyState::Idle;
                                true
                            } else if *my_id == exchange_id {
                                self.chats[idx].rekey = RekeyState::Idle;
                                false
                            } else {
                                false
                            }
                        }
                        RekeyState::Accepted { .. } => false,
                    };
                    if proceed {
                        if let Some(dh) = self.dh.as_ref() {
                            let p = dh.p;
                            let g = dh.g;
                            match py.allow_threads(move || dh_accept(&p, g, &g_a, &[])) {
                                Ok((g_b, new_key)) => {
                                    let new_fp = key_fingerprint(&new_key);
                                    self.chats[idx].rekey = RekeyState::Accepted {
                                        exchange_id,
                                        new_key: Box::new(new_key),
                                        new_fp,
                                    };
                                    let mut act = Vec::with_capacity(284);
                                    act.extend_from_slice(&ACTION_ACCEPT_KEY_CID.to_le_bytes());
                                    act.extend_from_slice(&exchange_id.to_le_bytes());
                                    write_tl_bytes(&mut act, &g_b);
                                    act.extend_from_slice(&new_fp.to_le_bytes());
                                    let pkt = self
                                        .seal_service_raw(idx, &act)
                                        .map_err(PyRuntimeError::new_err)?;
                                    replies.push(pkt);
                                }
                                Err(_) => {
                                    let mut act = Vec::with_capacity(12);
                                    act.extend_from_slice(&ACTION_ABORT_KEY_CID.to_le_bytes());
                                    act.extend_from_slice(&exchange_id.to_le_bytes());
                                    let pkt = self
                                        .seal_service_raw(idx, &act)
                                        .map_err(PyRuntimeError::new_err)?;
                                    replies.push(pkt);
                                }
                            }
                        }
                    }
                }
                ACTION_ACCEPT_KEY_CID => {
                    let exchange_id = read_i64(inner_body, &mut pos).map_err(PyValueError::new_err)?;
                    let g_b_raw = read_tl_bytes(inner_body, &mut pos).map_err(PyValueError::new_err)?;
                    let peer_fp = read_i64(inner_body, &mut pos).map_err(PyValueError::new_err)?;
                    let g_b: [u8; 256] = g_b_raw
                        .try_into()
                        .map_err(|_| PyValueError::new_err("invalid rekey g_b length"))?;
                    let secret_opt = match std::mem::replace(&mut self.chats[idx].rekey, RekeyState::Idle) {
                        RekeyState::Requested {
                            exchange_id: my_id,
                            secret,
                        } if my_id == exchange_id => Some(secret),
                        other => {
                            self.chats[idx].rekey = other;
                            None
                        }
                    };
                    if let (Some(secret), Some(dh)) = (secret_opt, self.dh.as_ref()) {
                        let p = dh.p;
                        let computed = py.allow_threads(move || dh_compute_shared(&p, &g_b, &secret));
                        let ok_key = computed.ok().and_then(|k| {
                            let fp = key_fingerprint(&k);
                            (fp == peer_fp).then_some((k, fp))
                        });
                        if let Some((new_key, new_fp)) = ok_key {
                            let mut act = Vec::with_capacity(20);
                            act.extend_from_slice(&ACTION_COMMIT_KEY_CID.to_le_bytes());
                            act.extend_from_slice(&exchange_id.to_le_bytes());
                            act.extend_from_slice(&new_fp.to_le_bytes());
                            let pkt = self
                                .seal_service_raw(idx, &act)
                                .map_err(PyRuntimeError::new_err)?;
                            replies.push(pkt);
                            self.chats[idx].rotate_key(new_key, new_fp, now_secs());
                            snapshot_needed = true;
                        } else {
                            let mut act = Vec::with_capacity(12);
                            act.extend_from_slice(&ACTION_ABORT_KEY_CID.to_le_bytes());
                            act.extend_from_slice(&exchange_id.to_le_bytes());
                            let pkt = self
                                .seal_service_raw(idx, &act)
                                .map_err(PyRuntimeError::new_err)?;
                            replies.push(pkt);
                        }
                    }
                }
                ACTION_COMMIT_KEY_CID => {
                    let exchange_id = read_i64(inner_body, &mut pos).map_err(PyValueError::new_err)?;
                    let peer_fp = read_i64(inner_body, &mut pos).map_err(PyValueError::new_err)?;
                    let accepted = match std::mem::replace(&mut self.chats[idx].rekey, RekeyState::Idle) {
                        RekeyState::Accepted {
                            exchange_id: my_id,
                            new_key,
                            new_fp,
                        } if my_id == exchange_id && new_fp == peer_fp => Some((new_key, new_fp)),
                        other => {
                            self.chats[idx].rekey = other;
                            None
                        }
                    };
                    if let Some((new_key, new_fp)) = accepted {
                        self.chats[idx].rotate_key(*new_key, new_fp, now_secs());
                        snapshot_needed = true;
                        let act = ACTION_NOOP_CID.to_le_bytes();
                        let pkt = self
                            .seal_service_raw(idx, &act)
                            .map_err(PyRuntimeError::new_err)?;
                        replies.push(pkt);
                    }
                }
                ACTION_ABORT_KEY_CID => {
                    let exchange_id = read_i64(inner_body, &mut pos).map_err(PyValueError::new_err)?;
                    let matches = match &self.chats[idx].rekey {
                        RekeyState::Requested { exchange_id: id, .. }
                        | RekeyState::Accepted { exchange_id: id, .. } => *id == exchange_id,
                        RekeyState::Idle => false,
                    };
                    if matches {
                        self.chats[idx].rekey = RekeyState::Idle;
                    }
                }
                ACTION_SET_TTL_CID => {
                    let ttl = read_i32(inner_body, &mut pos).map_err(PyValueError::new_err)?;
                    self.chats[idx].ttl = ttl;
                    let ev = PyDict::new(py);
                    ev.set_item("kind", "secret_update")?;
                    ev.set_item("action", "set_ttl")?;
                    ev.set_item("chat_id", self.chats[idx].chat_id)?;
                    ev.set_item("peer_id", self.chats[idx].peer_id)?;
                    ev.set_item("random_id", random_id)?;
                    ev.set_item("ttl", ttl)?;
                    ev.set_item("date", date)?;
                    events.append(ev)?;
                }
                ACTION_READ_CID | ACTION_DELETE_CID | ACTION_SCREENSHOT_CID => {
                    let vc = read_u32(inner_body, &mut pos).map_err(PyValueError::new_err)?;
                    if vc != VECTOR_CID {
                        return Err(PyValueError::new_err("expected vector cid in service action"));
                    }
                    let count = read_u32(inner_body, &mut pos).map_err(PyValueError::new_err)? as usize;
                    if count > (inner_body.len() - pos) / 8 {
                        return Err(PyValueError::new_err("service random_ids count overflow"));
                    }
                    let ids = PyList::empty(py);
                    for _ in 0..count {
                        ids.append(read_i64(inner_body, &mut pos).map_err(PyValueError::new_err)?)?;
                    }
                    let ev = PyDict::new(py);
                    let (kind, action) = match action_cid {
                        ACTION_READ_CID => ("secret_read", "read_messages"),
                        ACTION_SCREENSHOT_CID => ("secret_screenshot", "screenshot_messages"),
                        _ => ("secret_update", "delete_messages"),
                    };
                    ev.set_item("kind", kind)?;
                    ev.set_item("action", action)?;
                    ev.set_item("chat_id", self.chats[idx].chat_id)?;
                    ev.set_item("peer_id", self.chats[idx].peer_id)?;
                    ev.set_item("random_id", random_id)?;
                    ev.set_item("random_ids", ids)?;
                    ev.set_item("date", date)?;
                    events.append(ev)?;
                }
                ACTION_FLUSH_CID => {
                    let ev = PyDict::new(py);
                    ev.set_item("kind", "secret_update")?;
                    ev.set_item("action", "flush_history")?;
                    ev.set_item("chat_id", self.chats[idx].chat_id)?;
                    ev.set_item("peer_id", self.chats[idx].peer_id)?;
                    ev.set_item("random_id", random_id)?;
                    ev.set_item("date", date)?;
                    events.append(ev)?;
                }
                ACTION_TYPING_CID => {
                    let mut p2 = action_start;
                    let decoded_act = decode_to_py(py, &schema, inner_body, &mut p2, 16)?;
                    let ev = PyDict::new(py);
                    ev.set_item("kind", "secret_update")?;
                    ev.set_item("action", "typing")?;
                    ev.set_item("chat_id", self.chats[idx].chat_id)?;
                    ev.set_item("peer_id", self.chats[idx].peer_id)?;
                    ev.set_item("random_id", random_id)?;
                    ev.set_item("raw_action", decoded_act)?;
                    ev.set_item("date", date)?;
                    events.append(ev)?;
                }
                _ => {
                    let mut p2 = action_start;
                    let decoded_act = decode_to_py(py, &schema, inner_body, &mut p2, 24)?;
                    let ev = PyDict::new(py);
                    ev.set_item("kind", "secret_update")?;
                    ev.set_item("action", "custom")?;
                    ev.set_item("chat_id", self.chats[idx].chat_id)?;
                    ev.set_item("peer_id", self.chats[idx].peer_id)?;
                    ev.set_item("random_id", random_id)?;
                    ev.set_item("raw_action", decoded_act)?;
                    ev.set_item("date", date)?;
                    events.append(ev)?;
                }
            }
            return Ok(snapshot_needed);
        }

        if cid == DECRYPTED_MSG_CID {
            let flags = read_u32(inner_body, &mut pos).map_err(PyValueError::new_err)?;
            let random_id = read_i64(inner_body, &mut pos).map_err(PyValueError::new_err)?;
            let ttl = read_i32(inner_body, &mut pos).map_err(PyValueError::new_err)?;
            let text_raw = read_tl_bytes(inner_body, &mut pos).map_err(PyValueError::new_err)?;
            let ev = PyDict::new(py);
            ev.set_item(pyo3::intern!(py, "kind"), pyo3::intern!(py, "secret_msg"))?;
            ev.set_item(pyo3::intern!(py, "chat_id"), self.chats[idx].chat_id)?;
            ev.set_item(pyo3::intern!(py, "from_id"), self.chats[idx].peer_id)?;
            ev.set_item(pyo3::intern!(py, "peer_id"), self.chats[idx].peer_id)?;
            ev.set_item(pyo3::intern!(py, "date"), date)?;
            ev.set_item(pyo3::intern!(py, "random_id"), random_id)?;
            ev.set_item(pyo3::intern!(py, "ttl"), ttl)?;
            match std::str::from_utf8(text_raw) {
                Ok(s) => ev.set_item(pyo3::intern!(py, "text"), pyo3::types::PyString::new(py, s))?,
                Err(_) => {
                    let s = String::from_utf8_lossy(text_raw);
                    ev.set_item(pyo3::intern!(py, "text"), pyo3::types::PyString::new(py, &s))?;
                }
            }
            if (flags & (1 << 5)) != 0 {
                ev.set_item(pyo3::intern!(py, "silent"), true)?;
            }
            if (flags & (1 << 9)) != 0 {
                let media = decode_to_py(py, &schema, inner_body, &mut pos, 24)?;
                ev.set_item(pyo3::intern!(py, "media"), media)?;
            }
            if (flags & (1 << 7)) != 0 {
                let vc = read_u32(inner_body, &mut pos).map_err(PyValueError::new_err)?;
                if vc != VECTOR_CID {
                    return Err(PyValueError::new_err("expected vector cid for entities"));
                }
                let count = read_u32(inner_body, &mut pos).map_err(PyValueError::new_err)? as usize;
                if count > (inner_body.len() - pos) / 4 {
                    return Err(PyValueError::new_err("entities count overflow"));
                }
                let list = PyList::empty(py);
                for _ in 0..count {
                    list.append(decode_to_py(py, &schema, inner_body, &mut pos, 16)?)?;
                }
                ev.set_item(pyo3::intern!(py, "entities"), list)?;
            }
            if (flags & (1 << 11)) != 0 {
                let raw = read_tl_bytes(inner_body, &mut pos).map_err(PyValueError::new_err)?;
                let s = String::from_utf8_lossy(raw);
                ev.set_item(pyo3::intern!(py, "via_bot_name"), s.as_ref())?;
            }
            if (flags & (1 << 3)) != 0 {
                let reply_id = read_i64(inner_body, &mut pos).map_err(PyValueError::new_err)?;
                ev.set_item(pyo3::intern!(py, "reply_to_random_id"), reply_id)?;
            }
            if (flags & (1 << 17)) != 0 {
                let gid = read_i64(inner_body, &mut pos).map_err(PyValueError::new_err)?;
                ev.set_item(pyo3::intern!(py, "grouped_id"), gid)?;
            }
            if !file_obj.is_none() {
                ev.set_item(pyo3::intern!(py, "file"), file_obj)?;
            }
            events.append(ev)?;
            return Ok(snapshot_needed);
        }

        let mut dec_pos = 0usize;
        let decoded = decode_to_py(py, &schema, inner_body, &mut dec_pos, 32)?;
        let msg_dict = decoded.downcast::<PyDict>()?;
        let ev = PyDict::new(py);
        ev.set_item(pyo3::intern!(py, "kind"), pyo3::intern!(py, "secret_msg"))?;
        ev.set_item(pyo3::intern!(py, "chat_id"), self.chats[idx].chat_id)?;
        ev.set_item(pyo3::intern!(py, "from_id"), self.chats[idx].peer_id)?;
        ev.set_item(pyo3::intern!(py, "peer_id"), self.chats[idx].peer_id)?;
        ev.set_item(pyo3::intern!(py, "date"), date)?;
        if let Some(rid) = msg_dict.get_item("random_id")? {
            ev.set_item(pyo3::intern!(py, "random_id"), rid)?;
        }
        if let Some(ttl) = msg_dict.get_item("ttl")? {
            ev.set_item(pyo3::intern!(py, "ttl"), ttl)?;
        }
        if let Some(text) = msg_dict.get_item("message")? {
            ev.set_item(pyo3::intern!(py, "text"), text)?;
        } else {
            ev.set_item(pyo3::intern!(py, "text"), "")?;
        }
        if let Some(entities) = msg_dict.get_item("entities")? {
            ev.set_item(pyo3::intern!(py, "entities"), entities)?;
        }
        if let Some(media) = msg_dict.get_item("media")? {
            ev.set_item(pyo3::intern!(py, "media"), media)?;
        }
        if let Some(reply_to) = msg_dict.get_item("reply_to_random_id")? {
            ev.set_item(pyo3::intern!(py, "reply_to_random_id"), reply_to)?;
        }
        if let Some(silent) = msg_dict.get_item("silent")? {
            ev.set_item(pyo3::intern!(py, "silent"), silent)?;
        }
        if let Some(via_bot) = msg_dict.get_item("via_bot_name")? {
            ev.set_item(pyo3::intern!(py, "via_bot_name"), via_bot)?;
        }
        if let Some(grouped_id) = msg_dict.get_item("grouped_id")? {
            ev.set_item(pyo3::intern!(py, "grouped_id"), grouped_id)?;
        }
        if !file_obj.is_none() {
            ev.set_item(pyo3::intern!(py, "file"), file_obj)?;
        }
        ev.set_item(pyo3::intern!(py, "raw"), msg_dict)?;
        events.append(ev)?;
        Ok(snapshot_needed)
    }
}

#[pymethods]
impl _SecretEngine {
    #[new]
    #[pyo3(signature = (store_path=None, store_key=None, rekey_msg_limit=100))]
    fn new(
        store_path: Option<PathBuf>,
        store_key: Option<&[u8]>,
        rekey_msg_limit: u32,
    ) -> PyResult<Self> {
        let mut dh = None;
        let mut chats = Vec::new();
        let store = match (store_path, store_key) {
            (Some(path), Some(key_slice)) => {
                let key_arr: [u8; 32] = key_slice
                    .try_into()
                    .map_err(|_| PyValueError::new_err("store_key must be 32 bytes"))?;
                let mut s = SecretStore::open(path, &key_arr).map_err(PyRuntimeError::new_err)?;
                if let Ok((loaded_dh, loaded_chats)) = s.load() {
                    dh = loaded_dh;
                    chats = loaded_chats
                        .into_iter()
                        .map(ChatEntry::from_persisted)
                        .collect();
                }
                Some(s)
            }
            _ => None,
        };
        Ok(Self {
            chats,
            dh,
            pending_requests: Vec::new(),
            next_req_token: 1,
            payload_scratch: Vec::new(),
            crypto_scratch: Vec::new(),
            outbox: RingOutbox::new(),
            store,
            rekey_msg_limit: rekey_msg_limit.max(1),
        })
    }

    fn dh_version(&self) -> i32 {
        self.dh.as_ref().map(|d| d.version).unwrap_or(0)
    }

    fn set_dh_config(
        &mut self,
        py: Python<'_>,
        version: i32,
        p: &[u8],
        g: u32,
    ) -> PyResult<()> {
        if let Some(cur) = self.dh.as_ref() {
            if cur.version == version && cur.g == g && cur.p.as_slice() == p {
                return Ok(());
            }
        }
        let p_arr: [u8; 256] = p
            .try_into()
            .map_err(|_| PyValueError::new_err("DH prime must be 256 bytes"))?;
        py.allow_threads(move || validate_dh_group(&p_arr, g))
            .map_err(PyValueError::new_err)?;
        self.dh = Some(PersistedDh {
            version,
            g,
            p: p_arr,
        });
        self.persist_snapshot().map_err(PyRuntimeError::new_err)?;
        Ok(())
    }

    #[pyo3(signature = (server_random=None))]
    fn prepare_request(
        &mut self,
        py: Python<'_>,
        server_random: Option<&[u8]>,
    ) -> PyResult<(u64, Py<PyBytes>)> {
        let dh = self
            .dh
            .as_ref()
            .ok_or_else(|| PyRuntimeError::new_err("DH config not initialized"))?;
        let p = dh.p;
        let g = dh.g;
        let rnd = server_random.unwrap_or(&[]).to_vec();
        let (secret, g_a) = py
            .allow_threads(move || dh_generate_keypair(&p, g, &rnd))
            .map_err(PyRuntimeError::new_err)?;
        let token = self.next_req_token;
        self.next_req_token = self.next_req_token.wrapping_add(1).max(1);
        self.pending_requests.push((token, secret));
        Ok((token, PyBytes::new(py, &g_a).unbind()))
    }

    fn register_waiting(
        &mut self,
        chat_id: i32,
        access_hash: i64,
        peer_id: i64,
        token: u64,
    ) -> PyResult<()> {
        let pos = self
            .pending_requests
            .iter()
            .position(|(t, _)| *t == token)
            .ok_or_else(|| PyValueError::new_err("unknown DH request token"))?;
        let (_, secret) = self.pending_requests.swap_remove(pos);
        if let Some(idx) = self.find_chat(chat_id) {
            self.chats.swap_remove(idx);
        }
        let schema = active_schema();
        self.chats.push(ChatEntry {
            chat_id,
            access_hash,
            peer_id,
            is_creator: true,
            state: STATE_WAITING,
            layer: schema.max_layer.max(DEFAULT_LAYER),
            ttl: 0,
            in_seq: 0,
            out_seq: 0,
            key_used: 0,
            key_created_at: now_secs(),
            key_fp: 0,
            key: Zeroizing::new([0u8; 256]),
            prev_key_fp: 0,
            prev_key: None,
            pending_dh_secret: Some(Box::new(secret)),
            pending_g_a: None,
            rekey: RekeyState::Idle,
            gaps: Vec::new(),
        });
        Ok(())
    }

    fn finish_request(
        &mut self,
        py: Python<'_>,
        chat_id: i32,
        access_hash: i64,
        peer_id: i64,
        g_b: &[u8],
        peer_fp: i64,
    ) -> PyResult<(i64, Py<PyBytes>)> {
        let g_b_arr: [u8; 256] = g_b
            .try_into()
            .map_err(|_| PyValueError::new_err("g_b must be 256 bytes"))?;
        let idx = self
            .find_chat(chat_id)
            .ok_or_else(|| PyValueError::new_err("unknown waiting secret chat"))?;
        let dh = self
            .dh
            .as_ref()
            .ok_or_else(|| PyRuntimeError::new_err("DH config not initialized"))?;
        let p = dh.p;
        let secret = self.chats[idx]
            .pending_dh_secret
            .take()
            .ok_or_else(|| PyRuntimeError::new_err("missing pending DH secret"))?;
        let shared = py
            .allow_threads(move || dh_compute_shared(&p, &g_b_arr, &secret))
            .map_err(PyRuntimeError::new_err)?;
        let fp = key_fingerprint(&shared);
        if fp != peer_fp {
            return Err(PyValueError::new_err("secret chat key fingerprint mismatch"));
        }
        {
            let c = &mut self.chats[idx];
            c.access_hash = access_hash;
            if peer_id != 0 {
                c.peer_id = peer_id;
            }
            c.key = shared;
            c.key_fp = fp;
            c.key_used = 0;
            c.key_created_at = now_secs();
            c.state = STATE_READY;
        }
        let notify = self
            .build_notify_layer(idx)
            .map_err(PyRuntimeError::new_err)?;
        self.persist_snapshot().map_err(PyRuntimeError::new_err)?;
        Ok((notify.random_id, PyBytes::new(py, &notify.packet).unbind()))
    }

    fn register_requested(
        &mut self,
        chat_id: i32,
        access_hash: i64,
        peer_id: i64,
        g_a: &[u8],
    ) -> PyResult<()> {
        let g_a_arr: [u8; 256] = g_a
            .try_into()
            .map_err(|_| PyValueError::new_err("g_a must be 256 bytes"))?;
        if let Some(idx) = self.find_chat(chat_id) {
            if self.chats[idx].state == STATE_READY {
                return Ok(());
            }
            self.chats.swap_remove(idx);
        }
        let schema = active_schema();
        self.chats.push(ChatEntry {
            chat_id,
            access_hash,
            peer_id,
            is_creator: false,
            state: STATE_REQUESTED,
            layer: schema.max_layer.max(DEFAULT_LAYER),
            ttl: 0,
            in_seq: 0,
            out_seq: 0,
            key_used: 0,
            key_created_at: now_secs(),
            key_fp: 0,
            key: Zeroizing::new([0u8; 256]),
            prev_key_fp: 0,
            prev_key: None,
            pending_dh_secret: None,
            pending_g_a: Some(Box::new(g_a_arr)),
            rekey: RekeyState::Idle,
            gaps: Vec::new(),
        });
        Ok(())
    }

    #[pyo3(signature = (chat_id, server_random=None))]
    fn accept_chat(
        &mut self,
        py: Python<'_>,
        chat_id: i32,
        server_random: Option<&[u8]>,
    ) -> PyResult<(Py<PyBytes>, i64, i64, Py<PyBytes>)> {
        let idx = self
            .find_chat(chat_id)
            .ok_or_else(|| PyValueError::new_err("unknown secret chat request"))?;
        let g_a = self.chats[idx]
            .pending_g_a
            .take()
            .ok_or_else(|| PyValueError::new_err("secret chat has no pending g_a"))?;
        let dh = self
            .dh
            .as_ref()
            .ok_or_else(|| PyRuntimeError::new_err("DH config not initialized"))?;
        let p = dh.p;
        let g = dh.g;
        let rnd = server_random.unwrap_or(&[]).to_vec();
        let (g_b, shared) = py
            .allow_threads(move || dh_accept(&p, g, &g_a, &rnd))
            .map_err(PyRuntimeError::new_err)?;
        let fp = key_fingerprint(&shared);
        {
            let c = &mut self.chats[idx];
            c.key = shared;
            c.key_fp = fp;
            c.key_used = 0;
            c.key_created_at = now_secs();
            c.state = STATE_READY;
        }
        let notify = self
            .build_notify_layer(idx)
            .map_err(PyRuntimeError::new_err)?;
        self.persist_snapshot().map_err(PyRuntimeError::new_err)?;
        Ok((
            PyBytes::new(py, &g_b).unbind(),
            fp,
            notify.random_id,
            PyBytes::new(py, &notify.packet).unbind(),
        ))
    }

    fn discard_chat(&mut self, chat_id: i32) -> PyResult<bool> {
        self.outbox.remove_chat(chat_id);
        if let Some(idx) = self.find_chat(chat_id) {
            self.chats.swap_remove(idx);
            self.persist_snapshot().map_err(PyRuntimeError::new_err)?;
            return Ok(true);
        }
        Ok(false)
    }

    #[pyo3(signature = (chat_id, text, entities=None, media=None, ttl=None, reply_to_random_id=None, silent=false, via_bot_name=None, grouped_id=None))]
    #[allow(clippy::too_many_arguments)]
    fn encrypt_message(
        &mut self,
        py: Python<'_>,
        chat_id: i32,
        text: &str,
        entities: Option<&Bound<'_, PyList>>,
        media: Option<&Bound<'_, PyDict>>,
        ttl: Option<i32>,
        reply_to_random_id: Option<i64>,
        silent: bool,
        via_bot_name: Option<&str>,
        grouped_id: Option<i64>,
    ) -> PyResult<(i64, Py<PyBytes>, Option<(i64, Py<PyBytes>)>)> {
        let idx = self
            .find_chat(chat_id)
            .ok_or_else(|| PyValueError::new_err("unknown secret chat"))?;
        let random_id = rand_i64().map_err(PyRuntimeError::new_err)?;
        let (layer, in_seq_no, out_seq_no, is_creator, key_fp, eff_ttl) = {
            let c = &mut self.chats[idx];
            if c.state != STATE_READY {
                return Err(PyRuntimeError::new_err("secret chat is not ready"));
            }
            let out_seq_no = c.wire_out_seq();
            let in_seq_no = c.wire_in_seq();
            c.out_seq += 1;
            c.key_used += 1;
            (
                c.layer,
                in_seq_no,
                out_seq_no,
                c.is_creator,
                c.key_fp,
                ttl.unwrap_or(c.ttl),
            )
        };
        let mut flags: u32 = 0;
        if silent {
            flags |= 1 << 5;
        }
        if media.is_some() {
            flags |= 1 << 9;
        }
        if entities.is_some_and(|e| !e.is_empty()) {
            flags |= 1 << 7;
        }
        if via_bot_name.is_some() {
            flags |= 1 << 11;
        }
        if reply_to_random_id.is_some() {
            flags |= 1 << 3;
        }
        if grouped_id.is_some() {
            flags |= 1 << 17;
        }

        self.payload_scratch.clear();
        write_layer_envelope_header(&mut self.payload_scratch, layer, in_seq_no, out_seq_no)
            .map_err(PyRuntimeError::new_err)?;
        self.payload_scratch
            .extend_from_slice(&DECRYPTED_MSG_CID.to_le_bytes());
        self.payload_scratch
            .extend_from_slice(&flags.to_le_bytes());
        self.payload_scratch
            .extend_from_slice(&random_id.to_le_bytes());
        self.payload_scratch
            .extend_from_slice(&eff_ttl.to_le_bytes());
        write_tl_bytes(&mut self.payload_scratch, text.as_bytes());
        let schema = active_schema();
        if let Some(m) = media {
            let mname = m
                .get_item("_")?
                .ok_or_else(|| PyValueError::new_err("media missing '_'"))?;
            let mname_s = mname.downcast::<pyo3::types::PyString>()?.to_str()?;
            encode_dict(&schema, mname_s, m, &mut self.payload_scratch, 24)?;
        }
        if let Some(ents) = entities.filter(|e| !e.is_empty()) {
            self.payload_scratch
                .extend_from_slice(&VECTOR_CID.to_le_bytes());
            self.payload_scratch
                .extend_from_slice(&(ents.len() as u32).to_le_bytes());
            for el in ents.iter() {
                let d = el.downcast::<PyDict>()?;
                let ename = d
                    .get_item("_")?
                    .ok_or_else(|| PyValueError::new_err("entity missing '_'"))?;
                let ename_s = ename.downcast::<pyo3::types::PyString>()?.to_str()?;
                if ename_s == "inputMessageEntityMentionName" {
                    let off: i32 = d
                        .get_item("offset")?
                        .ok_or_else(|| PyValueError::new_err("entity missing offset"))?
                        .extract()?;
                    let len: i32 = d
                        .get_item("length")?
                        .ok_or_else(|| PyValueError::new_err("entity missing length"))?
                        .extract()?;
                    let uid_obj = d
                        .get_item("user_id")?
                        .ok_or_else(|| PyValueError::new_err("entity missing user_id"))?;
                    let uid: i32 = if let Ok(ud) = uid_obj.downcast::<PyDict>() {
                        ud.get_item("user_id")?
                            .ok_or_else(|| PyValueError::new_err("inputUser missing user_id"))?
                            .extract()?
                    } else {
                        uid_obj.extract()?
                    };
                    self.payload_scratch
                        .extend_from_slice(&0x352dca58u32.to_le_bytes());
                    self.payload_scratch.extend_from_slice(&off.to_le_bytes());
                    self.payload_scratch.extend_from_slice(&len.to_le_bytes());
                    self.payload_scratch.extend_from_slice(&uid.to_le_bytes());
                } else {
                    encode_dict(&schema, ename_s, d, &mut self.payload_scratch, 16)?;
                }
            }
        }
        if let Some(bot) = via_bot_name {
            write_tl_bytes(&mut self.payload_scratch, bot.as_bytes());
        }
        if let Some(reply_id) = reply_to_random_id {
            self.payload_scratch
                .extend_from_slice(&reply_id.to_le_bytes());
        }
        if let Some(gid) = grouped_id {
            self.payload_scratch.extend_from_slice(&gid.to_le_bytes());
        }

        let key = &self.chats[idx].key;
        seal_e2e_into(
            &mut self.crypto_scratch,
            key,
            key_fp,
            is_creator,
            &self.payload_scratch,
        )
        .map_err(PyRuntimeError::new_err)?;
        let out_bytes = PyBytes::new(py, &self.crypto_scratch).unbind();
        self.outbox.push(OutboxEntry {
            chat_id,
            wire_out_seq: out_seq_no,
            random_id,
            is_service: false,
            packet: self.crypto_scratch.clone(),
        });
        let rekey_pkt = self
            .maybe_start_rekey(idx)
            .map_err(PyRuntimeError::new_err)?
            .map(|p| (p.random_id, PyBytes::new(py, &p.packet).unbind()));
        self.persist_seq_tick(idx).map_err(PyRuntimeError::new_err)?;
        Ok((random_id, out_bytes, rekey_pkt))
    }

    fn encrypt_service(
        &mut self,
        py: Python<'_>,
        chat_id: i32,
        action_name: &str,
        action_args: &Bound<'_, PyDict>,
    ) -> PyResult<(i64, Py<PyBytes>)> {
        let idx = self
            .find_chat(chat_id)
            .ok_or_else(|| PyValueError::new_err("unknown secret chat"))?;
        if action_name == "decryptedMessageActionSetMessageTTL" {
            if let Some(v) = action_args.get_item("ttl_seconds")? {
                self.chats[idx].ttl = v.extract()?;
            }
        }
        let schema = active_schema();
        let mut action_buf = Vec::with_capacity(64);
        encode_dict(&schema, action_name, action_args, &mut action_buf, 24)?;
        let pkt = self
            .seal_service_raw(idx, &action_buf)
            .map_err(PyRuntimeError::new_err)?;
        self.persist_seq_tick(idx).map_err(PyRuntimeError::new_err)?;
        Ok((pkt.random_id, PyBytes::new(py, &pkt.packet).unbind()))
    }

    #[pyo3(signature = (chat_id, encrypted, date=0, file_obj=None))]
    fn decrypt_incoming<'py>(
        &mut self,
        py: Python<'py>,
        chat_id: i32,
        encrypted: &[u8],
        date: i32,
        file_obj: Option<&Bound<'py, PyAny>>,
    ) -> PyResult<(Py<PyList>, Py<PyList>)> {
        let idx = self
            .find_chat(chat_id)
            .ok_or_else(|| PyValueError::new_err("unknown secret chat"))?;
        if self.chats[idx].state != STATE_READY {
            return Err(PyRuntimeError::new_err("secret chat is not ready"));
        }
        if encrypted.len() < 40 {
            return Err(PyValueError::new_err("truncated encrypted message"));
        }
        let pkt_fp = i64::from_le_bytes(encrypted[0..8].try_into().unwrap());
        let is_creator = self.chats[idx].is_creator;
        let used_current = if pkt_fp == self.chats[idx].key_fp {
            true
        } else if self.chats[idx].prev_key.is_some() && pkt_fp == self.chats[idx].prev_key_fp {
            false
        } else {
            return Err(PyValueError::new_err("unknown secret key fingerprint"));
        };
        let (plain_off, plain_len, inner_layer, msg_out_seq, body_off, body_len) = {
            let key_ref: &[u8; 256] = if used_current {
                &self.chats[idx].key
            } else {
                self.chats[idx].prev_key.as_deref().unwrap()
            };
            let plain_slice = open_e2e_into(&mut self.crypto_scratch, key_ref, is_creator, encrypted)
                .map_err(PyValueError::new_err)?;
            let plain_len = plain_slice.len();
            let (layer, _peer_in_seq, out_seq, body_ref) =
                parse_layer_envelope(plain_slice).map_err(PyValueError::new_err)?;
            let body_len = body_ref.len();
            let body_off = 4 + (plain_len - body_len);
            (4usize, plain_len, layer, out_seq, body_off, body_len)
        };
        let expected_parity = self.chats[idx].expected_in_parity();
        if (msg_out_seq & 1) != expected_parity || msg_out_seq < 0 {
            return Err(PyValueError::new_err("invalid secret chat sequence parity"));
        }
        if used_current && self.chats[idx].prev_key.is_some() {
            self.chats[idx].clear_prev_key();
        }
        self.chats[idx].key_used += 1;

        let seq = msg_out_seq >> 1;
        let events = PyList::empty(py);
        let mut replies: Vec<OutgoingPacket> = Vec::new();
        let mut snapshot_needed = false;
        let file_bound = match file_obj {
            Some(f) => f.clone(),
            None => py.None().into_bound(py),
        };

        if seq < self.chats[idx].in_seq {
            let py_replies = PyList::empty(py);
            return Ok((events.unbind(), py_replies.unbind()));
        }

        if seq > self.chats[idx].in_seq {
            let missing_start = self.chats[idx].in_seq * 2 + expected_parity;
            let missing_end = (seq - 1) * 2 + expected_parity;
            let body_copy = self.crypto_scratch[plain_off..plain_off + plain_len].to_vec();
            let gaps = &mut self.chats[idx].gaps;
            if gaps.len() < MAX_GAPS && !gaps.iter().any(|(s, _)| *s == seq) {
                gaps.push((seq, body_copy));
                gaps.sort_unstable_by_key(|(s, _)| *s);
            }
            let resend = self
                .build_resend(idx, missing_start, missing_end)
                .map_err(PyRuntimeError::new_err)?;
            replies.push(resend);
        } else {
            let scratch_buf = std::mem::take(&mut self.crypto_scratch);
            self.chats[idx].in_seq += 1;
            let res = self.process_in_order_payload(
                py,
                idx,
                inner_layer,
                &scratch_buf[body_off..body_off + body_len],
                date,
                &file_bound,
                &events,
                &mut replies,
            );
            if self.crypto_scratch.capacity() < scratch_buf.capacity() {
                self.crypto_scratch = scratch_buf;
            }
            snapshot_needed |= res?;
            loop {
                let next_seq = self.chats[idx].in_seq;
                let next_pkt = if self.chats[idx]
                    .gaps
                    .first()
                    .is_some_and(|(s, _)| *s == next_seq)
                {
                    Some(self.chats[idx].gaps.remove(0).1)
                } else {
                    None
                };
                let Some(raw_plain) = next_pkt else {
                    break;
                };
                let (gl, _, _, gbody) =
                    parse_layer_envelope(&raw_plain).map_err(PyValueError::new_err)?;
                self.chats[idx].in_seq += 1;
                snapshot_needed |= self.process_in_order_payload(
                    py,
                    idx,
                    gl,
                    gbody,
                    date,
                    &file_bound,
                    &events,
                    &mut replies,
                )?;
            }
            if let Some(rekey_pkt) = self
                .maybe_start_rekey(idx)
                .map_err(PyRuntimeError::new_err)?
            {
                replies.push(rekey_pkt);
            }
        }

        if snapshot_needed {
            self.persist_snapshot().map_err(PyRuntimeError::new_err)?;
        } else {
            self.persist_seq_tick(idx).map_err(PyRuntimeError::new_err)?;
        }

        let py_replies = PyList::empty(py);
        for r in replies {
            let tup = (r.random_id, r.is_service, PyBytes::new(py, &r.packet));
            py_replies.append(tup)?;
        }
        Ok((events.unbind(), py_replies.unbind()))
    }

    fn chat_info(&self, py: Python<'_>, chat_id: i32) -> PyResult<Option<Py<PyDict>>> {
        match self.find_chat(chat_id) {
            Some(idx) => Ok(Some(self.chats[idx].info_dict(py)?)),
            None => Ok(None),
        }
    }

    fn list_chats(&self, py: Python<'_>) -> PyResult<Py<PyList>> {
        let list = PyList::empty(py);
        for c in &self.chats {
            list.append(c.info_dict(py)?)?;
        }
        Ok(list.unbind())
    }

    fn visual_fingerprint(&self, py: Python<'_>, chat_id: i32) -> PyResult<Py<PyDict>> {
        let idx = self
            .find_chat(chat_id)
            .ok_or_else(|| PyValueError::new_err("unknown secret chat"))?;
        let c = &self.chats[idx];
        if c.state != STATE_READY {
            return Err(PyRuntimeError::new_err("secret chat is not ready"));
        }
        let raw = visual_fingerprint(&c.key);
        let d = PyDict::new(py);
        d.set_item("key_fingerprint", c.key_fp)?;
        d.set_item("bytes", PyBytes::new(py, &raw))?;
        d.set_item("sha1_hex", hex::encode(&raw[..20]))?;
        d.set_item("sha256_hex", hex::encode(&raw[20..]))?;
        Ok(d.unbind())
    }

    fn flush_store(&mut self) -> PyResult<()> {
        self.persist_snapshot().map_err(PyRuntimeError::new_err)
    }

    fn stats(&self, py: Python<'_>) -> PyResult<Py<PyDict>> {
        let d = PyDict::new(py);
        d.set_item("chats", self.chats.len())?;
        d.set_item("outbox_items", self.outbox.items.len())?;
        d.set_item("outbox_bytes", self.outbox.bytes)?;
        d.set_item("chat_struct_bytes", std::mem::size_of::<ChatEntry>())?;
        Ok(d.unbind())
    }
}
