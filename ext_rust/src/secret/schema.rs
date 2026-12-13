use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyDict, PyFloat, PyInt, PyList, PyString};
use std::sync::{Arc, OnceLock, RwLock};

pub(crate) const BOOTSTRAP_SECRET_TL: &str = include_str!("bootstrap_secret.tl");
pub(crate) const VECTOR_CID: u32 = 0x1cb5c415;
pub(crate) const BOOL_TRUE_CID: u32 = 0x997275b5;
pub(crate) const BOOL_FALSE_CID: u32 = 0xbc799737;
pub(crate) const DECRYPTED_LAYER_CID: u32 = 0x1be31789;
pub(crate) const DECRYPTED_MSG_CID: u32 = 0x91cc4674;
pub(crate) const DECRYPTED_SERVICE_CID: u32 = 0x73164160;
pub(crate) const ACTION_SET_TTL_CID: u32 = 0xa1733aec;
pub(crate) const ACTION_READ_CID: u32 = 0x0c4f40be;
pub(crate) const ACTION_DELETE_CID: u32 = 0x65614304;
pub(crate) const ACTION_SCREENSHOT_CID: u32 = 0x8ac1f475;
pub(crate) const ACTION_FLUSH_CID: u32 = 0x6719e45c;
pub(crate) const ACTION_RESEND_CID: u32 = 0x511110b0;
pub(crate) const ACTION_NOTIFY_LAYER_CID: u32 = 0xf3048883;
pub(crate) const ACTION_TYPING_CID: u32 = 0xccb27641;
pub(crate) const ACTION_REQUEST_KEY_CID: u32 = 0xf3c9611b;
pub(crate) const ACTION_ACCEPT_KEY_CID: u32 = 0x6fe1735b;
pub(crate) const ACTION_ABORT_KEY_CID: u32 = 0xdd05ec6b;
pub(crate) const ACTION_COMMIT_KEY_CID: u32 = 0xec2e0b9b;
pub(crate) const ACTION_NOOP_CID: u32 = 0xa82fdd63;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(u8)]
pub(crate) enum FieldKind {
    Flags = 0,
    Int = 1,
    Long = 2,
    Double = 3,
    String = 4,
    Bytes = 5,
    Bool = 6,
    FlagTrue = 7,
    Boxed = 8,
    VecInt = 9,
    VecLong = 10,
    VecString = 11,
    VecBytes = 12,
    VecBoxed = 13,
}

#[derive(Clone, Copy, Debug)]
pub(crate) struct FieldDesc {
    pub(crate) name_off: u32,
    pub(crate) name_len: u16,
    pub(crate) kind: FieldKind,
    pub(crate) flag_bit: i8,
}

#[derive(Clone, Copy, Debug)]
pub(crate) struct CtorDesc {
    pub(crate) cid: u32,
    pub(crate) name_off: u32,
    pub(crate) name_len: u16,
    pub(crate) fields_off: u16,
    pub(crate) fields_len: u16,
    pub(crate) has_flags: bool,
}

pub(crate) struct SecretSchema {
    arena: Box<str>,
    ctors: Box<[CtorDesc]>,
    by_name: Box<[u32]>,
    fields: Box<[FieldDesc]>,
    pub(crate) max_layer: u32,
}

impl SecretSchema {
    pub(crate) fn compile(src: &str) -> Result<Self, &'static str> {
        let mut arena = String::with_capacity(4096);
        let mut ctors: Vec<CtorDesc> = Vec::with_capacity(96);
        let mut fields: Vec<FieldDesc> = Vec::with_capacity(256);
        let mut max_layer: u32 = 144;
        let mut in_functions = false;

        for raw_line in src.lines() {
            let line = raw_line.trim();
            if line.is_empty() {
                continue;
            }
            if let Some(rest) = line.strip_prefix("//") {
                let rest = rest.trim();
                if let Some(num) = rest
                    .strip_prefix("layer ")
                    .or_else(|| rest.strip_prefix("LAYER "))
                {
                    if let Ok(v) = num.trim().parse::<u32>() {
                        if v > max_layer {
                            max_layer = v;
                        }
                    }
                }
                continue;
            }
            if line.starts_with("---functions---") {
                in_functions = true;
                continue;
            }
            if line.starts_with("---types---") {
                in_functions = false;
                continue;
            }
            if in_functions {
                continue;
            }
            let Some((name, rest)) = line.trim_end_matches(';').split_once('#') else {
                continue;
            };
            if name.is_empty()
                || !name
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'.'))
            {
                continue;
            }
            let cid_len = rest.bytes().take_while(|b| b.is_ascii_hexdigit()).count();
            if cid_len == 0 {
                continue;
            }
            let Some((field_text, result)) = rest[cid_len..].split_once('=') else {
                continue;
            };
            if result.trim().is_empty() {
                continue;
            }
            let cid = u32::from_str_radix(&rest[..cid_len], 16)
                .map_err(|_| "secret TL constructor id overflow")?;
            let name_off = arena.len() as u32;
            arena.push_str(name);
            let name_len = name.len() as u16;
            let fields_off = fields.len() as u16;
            let mut has_flags = false;
            for tok in field_text.split_whitespace() {
                if tok.starts_with('{') {
                    continue;
                }
                let Some((fname, ftype)) = tok.split_once(':') else {
                    continue;
                };
                let (flag_bit, inner) = if let Some(rest) = ftype.strip_prefix("flags.") {
                    if let Some((bit_s, ty)) = rest.split_once('?') {
                        let bit: i8 = bit_s
                            .parse::<u8>()
                            .ok()
                            .filter(|&b| b < 32)
                            .map(|b| b as i8)
                            .ok_or("invalid secret TL flag bit")?;
                        (bit, ty)
                    } else {
                        (-1, ftype)
                    }
                } else {
                    (-1, ftype)
                };
                let kind = parse_field_kind(inner);
                if kind == FieldKind::Flags {
                    has_flags = true;
                }
                let f_off = arena.len() as u32;
                arena.push_str(fname);
                fields.push(FieldDesc {
                    name_off: f_off,
                    name_len: fname.len() as u16,
                    kind,
                    flag_bit,
                });
            }
            let fields_len = (fields.len() as u16) - fields_off;
            ctors.push(CtorDesc {
                cid,
                name_off,
                name_len,
                fields_off,
                fields_len,
                has_flags,
            });
        }

        ctors.sort_unstable_by_key(|c| c.cid);
        ctors.dedup_by_key(|c| c.cid);
        let arena_box: Box<str> = arena.into_boxed_str();
        let mut by_name: Vec<u32> = (0..ctors.len() as u32).collect();
        by_name.sort_unstable_by(|&a, &b| {
            let ca = &ctors[a as usize];
            let cb = &ctors[b as usize];
            let na = &arena_box[ca.name_off as usize..ca.name_off as usize + ca.name_len as usize];
            let nb = &arena_box[cb.name_off as usize..cb.name_off as usize + cb.name_len as usize];
            na.cmp(nb)
        });

        Ok(Self {
            arena: arena_box,
            ctors: ctors.into_boxed_slice(),
            by_name: by_name.into_boxed_slice(),
            fields: fields.into_boxed_slice(),
            max_layer,
        })
    }

    #[inline]
    pub(crate) fn str_at(&self, off: u32, len: u16) -> &str {
        let s = off as usize;
        &self.arena[s..s + len as usize]
    }

    #[inline]
    pub(crate) fn by_cid(&self, cid: u32) -> Option<&CtorDesc> {
        self.ctors
            .binary_search_by_key(&cid, |c| c.cid)
            .ok()
            .map(|idx| &self.ctors[idx])
    }

    #[inline]
    pub(crate) fn by_name(&self, name: &str) -> Option<&CtorDesc> {
        self.by_name
            .binary_search_by(|&idx| {
                let c = &self.ctors[idx as usize];
                self.str_at(c.name_off, c.name_len).cmp(name)
            })
            .ok()
            .map(|pos| &self.ctors[self.by_name[pos] as usize])
    }

    #[inline]
    pub(crate) fn ctor_fields(&self, c: &CtorDesc) -> &[FieldDesc] {
        let s = c.fields_off as usize;
        &self.fields[s..s + c.fields_len as usize]
    }

    pub(crate) fn ctor_count(&self) -> usize {
        self.ctors.len()
    }

    pub(crate) fn memory_bytes(&self) -> usize {
        self.arena.len()
            + self.ctors.len() * std::mem::size_of::<CtorDesc>()
            + self.by_name.len() * std::mem::size_of::<u32>()
            + self.fields.len() * std::mem::size_of::<FieldDesc>()
    }
}

fn parse_field_kind(raw: &str) -> FieldKind {
    let raw = raw.trim().trim_start_matches('%');
    if raw == "#" {
        return FieldKind::Flags;
    }
    if let Some(inner) = raw
        .strip_prefix("Vector<")
        .or_else(|| raw.strip_prefix("vector<"))
        .and_then(|s| s.strip_suffix('>'))
    {
        return match inner.trim() {
            "int" => FieldKind::VecInt,
            "long" => FieldKind::VecLong,
            "string" => FieldKind::VecString,
            "bytes" => FieldKind::VecBytes,
            _ => FieldKind::VecBoxed,
        };
    }
    match raw {
        "int" => FieldKind::Int,
        "long" => FieldKind::Long,
        "double" => FieldKind::Double,
        "string" => FieldKind::String,
        "bytes" => FieldKind::Bytes,
        "Bool" => FieldKind::Bool,
        "true" | "True" => FieldKind::FlagTrue,
        _ => FieldKind::Boxed,
    }
}

static SECRET_SCHEMA: OnceLock<RwLock<Arc<SecretSchema>>> = OnceLock::new();

pub(crate) fn active_schema() -> Arc<SecretSchema> {
    let lock = SECRET_SCHEMA.get_or_init(|| {
        let compiled =
            SecretSchema::compile(BOOTSTRAP_SECRET_TL).expect("bootstrap secret schema invalid");
        RwLock::new(Arc::new(compiled))
    });
    Arc::clone(&lock.read().unwrap())
}

#[inline]
pub(crate) fn write_tl_bytes(out: &mut Vec<u8>, data: &[u8]) {
    let len = data.len();
    if len < 254 {
        out.push(len as u8);
        out.extend_from_slice(data);
        let pad = (4 - ((len + 1) & 3)) & 3;
        out.resize(out.len() + pad, 0);
    } else {
        out.push(254);
        out.push((len & 0xff) as u8);
        out.push(((len >> 8) & 0xff) as u8);
        out.push(((len >> 16) & 0xff) as u8);
        out.extend_from_slice(data);
        let pad = (4 - (len & 3)) & 3;
        out.resize(out.len() + pad, 0);
    }
}

#[inline]
pub(crate) fn read_tl_bytes<'a>(data: &'a [u8], pos: &mut usize) -> Result<&'a [u8], &'static str> {
    if *pos >= data.len() {
        return Err("unexpected EOF reading TL bytes");
    }
    let first = data[*pos] as usize;
    let (len, header) = if first < 254 {
        (first, 1usize)
    } else {
        if *pos + 4 > data.len() {
            return Err("unexpected EOF reading long TL bytes header");
        }
        let l = (data[*pos + 1] as usize)
            | ((data[*pos + 2] as usize) << 8)
            | ((data[*pos + 3] as usize) << 16);
        (l, 4usize)
    };
    let start = *pos + header;
    let end = start.checked_add(len).ok_or("TL bytes length overflow")?;
    let total = (header + len + 3) & !3;
    let next = (*pos).checked_add(total).ok_or("TL bytes offset overflow")?;
    if next > data.len() {
        return Err("unexpected EOF in TL bytes payload");
    }
    *pos = next;
    Ok(&data[start..end])
}

#[inline]
pub(crate) fn read_u32(data: &[u8], pos: &mut usize) -> Result<u32, &'static str> {
    if *pos + 4 > data.len() {
        return Err("unexpected EOF reading u32");
    }
    let v = u32::from_le_bytes(data[*pos..*pos + 4].try_into().unwrap());
    *pos += 4;
    Ok(v)
}

#[inline]
pub(crate) fn read_i32(data: &[u8], pos: &mut usize) -> Result<i32, &'static str> {
    Ok(read_u32(data, pos)? as i32)
}

#[inline]
pub(crate) fn read_i64(data: &[u8], pos: &mut usize) -> Result<i64, &'static str> {
    if *pos + 8 > data.len() {
        return Err("unexpected EOF reading i64");
    }
    let v = i64::from_le_bytes(data[*pos..*pos + 8].try_into().unwrap());
    *pos += 8;
    Ok(v)
}

#[inline]
pub(crate) fn read_f64(data: &[u8], pos: &mut usize) -> Result<f64, &'static str> {
    if *pos + 8 > data.len() {
        return Err("unexpected EOF reading f64");
    }
    let v = f64::from_le_bytes(data[*pos..*pos + 8].try_into().unwrap());
    *pos += 8;
    Ok(v)
}

pub(crate) fn encode_dict(
    schema: &SecretSchema,
    name: &str,
    dict: &Bound<'_, PyDict>,
    out: &mut Vec<u8>,
    depth: u8,
) -> PyResult<()> {
    if depth == 0 {
        return Err(PyValueError::new_err("secret TL nesting limit exceeded"));
    }
    let ctor = schema
        .by_name(name)
        .ok_or_else(|| PyValueError::new_err(format!("unknown secret TL constructor: {name}")))?;
    out.extend_from_slice(&ctor.cid.to_le_bytes());
    let fields = schema.ctor_fields(ctor);
    let mut computed_flags: u32 = 0;
    if ctor.has_flags {
        for f in fields {
            if f.flag_bit >= 0 {
                let fname = schema.str_at(f.name_off, f.name_len);
                if let Some(val) = dict.get_item(fname)? {
                    if !val.is_none() {
                        if f.kind == FieldKind::FlagTrue {
                            if val.is_truthy()? {
                                computed_flags |= 1u32 << (f.flag_bit as u32);
                            }
                        } else {
                            computed_flags |= 1u32 << (f.flag_bit as u32);
                        }
                    }
                }
            }
        }
    }
    for f in fields {
        if f.kind == FieldKind::Flags {
            out.extend_from_slice(&computed_flags.to_le_bytes());
            continue;
        }
        if f.flag_bit >= 0 && (computed_flags & (1u32 << (f.flag_bit as u32))) == 0 {
            continue;
        }
        if f.kind == FieldKind::FlagTrue {
            continue;
        }
        let fname = schema.str_at(f.name_off, f.name_len);
        let item = dict.get_item(fname)?;
        match f.kind {
            FieldKind::Int => {
                let v: i32 = match item {
                    Some(x) if !x.is_none() => x.extract()?,
                    _ => 0,
                };
                out.extend_from_slice(&v.to_le_bytes());
            }
            FieldKind::Long => {
                let v: i64 = match item {
                    Some(x) if !x.is_none() => x.extract()?,
                    _ => 0,
                };
                out.extend_from_slice(&v.to_le_bytes());
            }
            FieldKind::Double => {
                let v: f64 = match item {
                    Some(x) if !x.is_none() => x.extract()?,
                    _ => 0.0,
                };
                out.extend_from_slice(&v.to_le_bytes());
            }
            FieldKind::String => {
                if let Some(x) = item.filter(|x| !x.is_none()) {
                    if let Ok(s) = x.downcast::<PyString>() {
                        write_tl_bytes(out, s.to_str()?.as_bytes());
                    } else if let Ok(b) = x.downcast::<PyBytes>() {
                        write_tl_bytes(out, b.as_bytes());
                    } else {
                        let s: String = x.extract()?;
                        write_tl_bytes(out, s.as_bytes());
                    }
                } else {
                    write_tl_bytes(out, &[]);
                }
            }
            FieldKind::Bytes => {
                if let Some(x) = item.filter(|x| !x.is_none()) {
                    if let Ok(b) = x.downcast::<PyBytes>() {
                        write_tl_bytes(out, b.as_bytes());
                    } else {
                        let b: Vec<u8> = x.extract()?;
                        write_tl_bytes(out, &b);
                    }
                } else {
                    write_tl_bytes(out, &[]);
                }
            }
            FieldKind::Bool => {
                let v = match item {
                    Some(x) if !x.is_none() => x.is_truthy()?,
                    _ => false,
                };
                let cid = if v { BOOL_TRUE_CID } else { BOOL_FALSE_CID };
                out.extend_from_slice(&cid.to_le_bytes());
            }
            FieldKind::Boxed => {
                let x = item
                    .filter(|x| !x.is_none())
                    .ok_or_else(|| PyValueError::new_err(format!("missing secret TL field: {fname}")))?;
                encode_boxed_py(schema, &x, out, depth - 1)?;
            }
            FieldKind::VecInt => {
                out.extend_from_slice(&VECTOR_CID.to_le_bytes());
                if let Some(x) = item.filter(|x| !x.is_none()) {
                    let list = x.downcast::<PyList>()?;
                    out.extend_from_slice(&(list.len() as u32).to_le_bytes());
                    for el in list.iter() {
                        let v: i32 = el.extract()?;
                        out.extend_from_slice(&v.to_le_bytes());
                    }
                } else {
                    out.extend_from_slice(&0u32.to_le_bytes());
                }
            }
            FieldKind::VecLong => {
                out.extend_from_slice(&VECTOR_CID.to_le_bytes());
                if let Some(x) = item.filter(|x| !x.is_none()) {
                    let list = x.downcast::<PyList>()?;
                    out.extend_from_slice(&(list.len() as u32).to_le_bytes());
                    for el in list.iter() {
                        let v: i64 = el.extract()?;
                        out.extend_from_slice(&v.to_le_bytes());
                    }
                } else {
                    out.extend_from_slice(&0u32.to_le_bytes());
                }
            }
            FieldKind::VecString => {
                out.extend_from_slice(&VECTOR_CID.to_le_bytes());
                if let Some(x) = item.filter(|x| !x.is_none()) {
                    let list = x.downcast::<PyList>()?;
                    out.extend_from_slice(&(list.len() as u32).to_le_bytes());
                    for el in list.iter() {
                        let s: String = el.extract()?;
                        write_tl_bytes(out, s.as_bytes());
                    }
                } else {
                    out.extend_from_slice(&0u32.to_le_bytes());
                }
            }
            FieldKind::VecBytes => {
                out.extend_from_slice(&VECTOR_CID.to_le_bytes());
                if let Some(x) = item.filter(|x| !x.is_none()) {
                    let list = x.downcast::<PyList>()?;
                    out.extend_from_slice(&(list.len() as u32).to_le_bytes());
                    for el in list.iter() {
                        let b: Vec<u8> = el.extract()?;
                        write_tl_bytes(out, &b);
                    }
                } else {
                    out.extend_from_slice(&0u32.to_le_bytes());
                }
            }
            FieldKind::VecBoxed => {
                out.extend_from_slice(&VECTOR_CID.to_le_bytes());
                if let Some(x) = item.filter(|x| !x.is_none()) {
                    let list = x.downcast::<PyList>()?;
                    out.extend_from_slice(&(list.len() as u32).to_le_bytes());
                    for el in list.iter() {
                        encode_boxed_py(schema, &el, out, depth - 1)?;
                    }
                } else {
                    out.extend_from_slice(&0u32.to_le_bytes());
                }
            }
            FieldKind::Flags | FieldKind::FlagTrue => {}
        }
    }
    Ok(())
}

fn encode_boxed_py(
    schema: &SecretSchema,
    val: &Bound<'_, PyAny>,
    out: &mut Vec<u8>,
    depth: u8,
) -> PyResult<()> {
    if let Ok(b) = val.downcast::<PyBytes>() {
        out.extend_from_slice(b.as_bytes());
        return Ok(());
    }
    let d = val.downcast::<PyDict>()?;
    let name_obj = d
        .get_item("_")?
        .ok_or_else(|| PyValueError::new_err("missing '_' constructor name"))?;
    let name = name_obj.downcast::<PyString>()?.to_str()?;
    encode_dict(schema, name, d, out, depth)
}

pub(crate) fn decode_to_py<'py>(
    py: Python<'py>,
    schema: &SecretSchema,
    data: &[u8],
    pos: &mut usize,
    depth: u8,
) -> PyResult<Bound<'py, PyAny>> {
    if depth == 0 {
        return Err(PyValueError::new_err("secret TL decode nesting limit exceeded"));
    }
    let cid = read_u32(data, pos).map_err(PyValueError::new_err)?;
    if cid == BOOL_TRUE_CID {
        return Ok(PyBool::new(py, true).to_owned().into_any());
    }
    if cid == BOOL_FALSE_CID {
        return Ok(PyBool::new(py, false).to_owned().into_any());
    }
    let ctor = schema
        .by_cid(cid)
        .ok_or_else(|| PyValueError::new_err(format!("unknown secret TL cid: 0x{cid:08x}")))?;
    let dict = PyDict::new(py);
    dict.set_item(pyo3::intern!(py, "_"), schema.str_at(ctor.name_off, ctor.name_len))?;
    let mut flags: u32 = 0;
    for f in schema.ctor_fields(ctor) {
        if f.kind == FieldKind::Flags {
            flags = read_u32(data, pos).map_err(PyValueError::new_err)?;
            continue;
        }
        if f.flag_bit >= 0 && (flags & (1u32 << (f.flag_bit as u32))) == 0 {
            continue;
        }
        let fname = schema.str_at(f.name_off, f.name_len);
        match f.kind {
            FieldKind::FlagTrue => {
                dict.set_item(fname, true)?;
            }
            FieldKind::Int => {
                let v = read_i32(data, pos).map_err(PyValueError::new_err)?;
                dict.set_item(fname, PyInt::new(py, v))?;
            }
            FieldKind::Long => {
                let v = read_i64(data, pos).map_err(PyValueError::new_err)?;
                dict.set_item(fname, PyInt::new(py, v))?;
            }
            FieldKind::Double => {
                let v = read_f64(data, pos).map_err(PyValueError::new_err)?;
                dict.set_item(fname, PyFloat::new(py, v))?;
            }
            FieldKind::String => {
                let raw = read_tl_bytes(data, pos).map_err(PyValueError::new_err)?;
                match std::str::from_utf8(raw) {
                    Ok(s) => dict.set_item(fname, PyString::new(py, s))?,
                    Err(_) => {
                        let s = String::from_utf8_lossy(raw);
                        dict.set_item(fname, PyString::new(py, &s))?;
                    }
                }
            }
            FieldKind::Bytes => {
                let raw = read_tl_bytes(data, pos).map_err(PyValueError::new_err)?;
                dict.set_item(fname, PyBytes::new(py, raw))?;
            }
            FieldKind::Bool => {
                let b_cid = read_u32(data, pos).map_err(PyValueError::new_err)?;
                dict.set_item(fname, b_cid == BOOL_TRUE_CID)?;
            }
            FieldKind::Boxed => {
                let v = decode_to_py(py, schema, data, pos, depth - 1)?;
                dict.set_item(fname, v)?;
            }
            FieldKind::VecInt => {
                let vc = read_u32(data, pos).map_err(PyValueError::new_err)?;
                if vc != VECTOR_CID {
                    return Err(PyValueError::new_err("expected vector cid"));
                }
                let count = read_u32(data, pos).map_err(PyValueError::new_err)? as usize;
                if count > (data.len() - *pos) / 4 {
                    return Err(PyValueError::new_err("vector<int> count exceeds buffer"));
                }
                let list = PyList::empty(py);
                for _ in 0..count {
                    list.append(read_i32(data, pos).map_err(PyValueError::new_err)?)?;
                }
                dict.set_item(fname, list)?;
            }
            FieldKind::VecLong => {
                let vc = read_u32(data, pos).map_err(PyValueError::new_err)?;
                if vc != VECTOR_CID {
                    return Err(PyValueError::new_err("expected vector cid"));
                }
                let count = read_u32(data, pos).map_err(PyValueError::new_err)? as usize;
                if count > (data.len() - *pos) / 8 {
                    return Err(PyValueError::new_err("vector<long> count exceeds buffer"));
                }
                let list = PyList::empty(py);
                for _ in 0..count {
                    list.append(read_i64(data, pos).map_err(PyValueError::new_err)?)?;
                }
                dict.set_item(fname, list)?;
            }
            FieldKind::VecString => {
                let vc = read_u32(data, pos).map_err(PyValueError::new_err)?;
                if vc != VECTOR_CID {
                    return Err(PyValueError::new_err("expected vector cid"));
                }
                let count = read_u32(data, pos).map_err(PyValueError::new_err)? as usize;
                if count > (data.len() - *pos) / 4 {
                    return Err(PyValueError::new_err("vector<string> count exceeds buffer"));
                }
                let list = PyList::empty(py);
                for _ in 0..count {
                    let raw = read_tl_bytes(data, pos).map_err(PyValueError::new_err)?;
                    list.append(String::from_utf8_lossy(raw).as_ref())?;
                }
                dict.set_item(fname, list)?;
            }
            FieldKind::VecBytes => {
                let vc = read_u32(data, pos).map_err(PyValueError::new_err)?;
                if vc != VECTOR_CID {
                    return Err(PyValueError::new_err("expected vector cid"));
                }
                let count = read_u32(data, pos).map_err(PyValueError::new_err)? as usize;
                if count > (data.len() - *pos) / 4 {
                    return Err(PyValueError::new_err("vector<bytes> count exceeds buffer"));
                }
                let list = PyList::empty(py);
                for _ in 0..count {
                    let raw = read_tl_bytes(data, pos).map_err(PyValueError::new_err)?;
                    list.append(PyBytes::new(py, raw))?;
                }
                dict.set_item(fname, list)?;
            }
            FieldKind::VecBoxed => {
                let vc = read_u32(data, pos).map_err(PyValueError::new_err)?;
                if vc != VECTOR_CID {
                    return Err(PyValueError::new_err("expected vector cid"));
                }
                let count = read_u32(data, pos).map_err(PyValueError::new_err)? as usize;
                if count > (data.len() - *pos) / 4 {
                    return Err(PyValueError::new_err("vector<boxed> count exceeds buffer"));
                }
                let list = PyList::empty(py);
                for _ in 0..count {
                    list.append(decode_to_py(py, schema, data, pos, depth - 1)?)?;
                }
                dict.set_item(fname, list)?;
            }
            FieldKind::Flags => {}
        }
    }
    Ok(dict.into_any())
}

pub(crate) fn write_layer_envelope_header(
    out: &mut Vec<u8>,
    layer: u32,
    in_seq_no: i32,
    out_seq_no: i32,
) -> Result<(), &'static str> {
    out.extend_from_slice(&DECRYPTED_LAYER_CID.to_le_bytes());
    let mut rnd = [0u8; 15];
    getrandom::fill(&mut rnd).map_err(|_| "random generator failed")?;
    write_tl_bytes(out, &rnd);
    out.extend_from_slice(&(layer as i32).to_le_bytes());
    out.extend_from_slice(&in_seq_no.to_le_bytes());
    out.extend_from_slice(&out_seq_no.to_le_bytes());
    Ok(())
}

pub(crate) fn parse_layer_envelope<'a>(
    payload: &'a [u8],
) -> Result<(u32, i32, i32, &'a [u8]), &'static str> {
    let mut pos = 0usize;
    let cid = read_u32(payload, &mut pos)?;
    if cid != DECRYPTED_LAYER_CID {
        return Err("expected decryptedMessageLayer");
    }
    let _rnd = read_tl_bytes(payload, &mut pos)?;
    let layer = read_i32(payload, &mut pos)? as u32;
    let in_seq_no = read_i32(payload, &mut pos)?;
    let out_seq_no = read_i32(payload, &mut pos)?;
    Ok((layer, in_seq_no, out_seq_no, &payload[pos..]))
}

#[pyfunction]
pub(crate) fn load_secret_schema_tl(py: Python<'_>, tl_text: &str) -> PyResult<Py<PyDict>> {
    let compiled = SecretSchema::compile(tl_text).map_err(PyValueError::new_err)?;
    let count = compiled.ctor_count();
    let max_layer = compiled.max_layer;
    let mem = compiled.memory_bytes();
    let lock = SECRET_SCHEMA.get_or_init(|| RwLock::new(Arc::new(SecretSchema::compile(BOOTSTRAP_SECRET_TL).unwrap())));
    *lock.write().unwrap() = Arc::new(compiled);
    let d = PyDict::new(py);
    d.set_item("layer", max_layer)?;
    d.set_item("constructors", count)?;
    d.set_item("bytes", mem)?;
    Ok(d.unbind())
}

#[pyfunction]
pub(crate) fn secret_schema_info(py: Python<'_>) -> PyResult<Py<PyDict>> {
    let schema = active_schema();
    let d = PyDict::new(py);
    d.set_item("layer", schema.max_layer)?;
    d.set_item("constructors", schema.ctor_count())?;
    d.set_item("bytes", schema.memory_bytes())?;
    Ok(d.unbind())
}

#[pyfunction]
pub(crate) fn secret_serialize(
    py: Python<'_>,
    name: &str,
    args: &Bound<'_, PyDict>,
) -> PyResult<Py<PyBytes>> {
    let schema = active_schema();
    let mut buf = Vec::with_capacity(128);
    encode_dict(&schema, name, args, &mut buf, 32)?;
    Ok(PyBytes::new(py, &buf).unbind())
}

#[pyfunction]
pub(crate) fn secret_deserialize<'py>(
    py: Python<'py>,
    data: &[u8],
) -> PyResult<Bound<'py, PyAny>> {
    let schema = active_schema();
    let mut pos = 0usize;
    decode_to_py(py, &schema, data, &mut pos, 32)
}
