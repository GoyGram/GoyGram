use std::collections::VecDeque;
use std::fs::File;
use std::io::{self, BufReader, BufWriter, Cursor, Read, Seek, SeekFrom, Write};

const OGG_MAX_PAGE_SEGMENTS: usize = 255;
const OGG_OPUS_PRE_SKIP: u16 = 312;
const OGG_OPUS_SAMPLE_RATE: u32 = 48_000;
const OGG_DEFAULT_FRAME_SAMPLES: u64 = 960;
const IVF_MAX_FRAME_SIZE: usize = 64 * 1024 * 1024;

const OGG_CRC_TABLE: [u32; 256] = {
    let mut table = [0u32; 256];
    let mut i = 0usize;
    while i < 256 {
        let mut r = (i as u32) << 24;
        let mut j = 0;
        while j < 8 {
            if (r & 0x8000_0000) != 0 {
                r = (r << 1) ^ 0x04c1_1db7;
            } else {
                r <<= 1;
            }
            j += 1;
        }
        table[i] = r;
        i += 1;
    }
    table
};

pub(crate) fn ogg_crc32(data: &[u8]) -> u32 {
    let mut crc = 0u32;
    for &b in data {
        crc = (crc << 8) ^ OGG_CRC_TABLE[((crc >> 24) as u8 ^ b) as usize];
    }
    crc
}

enum MediaSource {
    Memory(Cursor<Vec<u8>>),
    File(BufReader<File>),
}

impl Read for MediaSource {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        match self {
            Self::Memory(c) => c.read(buf),
            Self::File(r) => r.read(buf),
        }
    }
}

enum MediaSink {
    Memory(Vec<u8>),
    File(BufWriter<File>),
}

impl MediaSink {
    fn write_all(&mut self, data: &[u8]) -> io::Result<()> {
        match self {
            Self::Memory(buf) => {
                buf.extend_from_slice(data);
                Ok(())
            }
            Self::File(w) => w.write_all(data),
        }
    }
}

pub(crate) struct OggOpusReader {
    source: MediaSource,
    sample_rate: u32,
    channels: u8,
    pre_skip: u16,
    seen_head: bool,
    page_buf: Vec<u8>,
    partial: Vec<u8>,
    pending: VecDeque<Vec<u8>>,
}

impl OggOpusReader {
    pub(crate) fn from_slice(data: &[u8]) -> Result<Self, &'static str> {
        Self::init(MediaSource::Memory(Cursor::new(data.to_vec())))
    }

    pub(crate) fn from_file(file: File) -> Result<Self, &'static str> {
        Self::init(MediaSource::File(BufReader::new(file)))
    }

    fn init(source: MediaSource) -> Result<Self, &'static str> {
        let mut reader = Self {
            source,
            sample_rate: OGG_OPUS_SAMPLE_RATE,
            channels: 1,
            pre_skip: 0,
            seen_head: false,
            page_buf: Vec::with_capacity(4096),
            partial: Vec::with_capacity(512),
            pending: VecDeque::new(),
        };
        for _ in 0..16 {
            if !reader.read_page()? {
                break;
            }
            if reader.seen_head {
                break;
            }
        }
        if !reader.seen_head {
            return Err("missing OpusHead header");
        }
        Ok(reader)
    }

    pub(crate) fn sample_rate(&self) -> u32 {
        self.sample_rate
    }

    pub(crate) fn channels(&self) -> u8 {
        self.channels
    }

    pub(crate) fn pre_skip(&self) -> u16 {
        self.pre_skip
    }

    pub(crate) fn next_packet(&mut self) -> Option<Vec<u8>> {
        loop {
            if let Some(pkt) = self.pending.pop_front() {
                return Some(pkt);
            }
            match self.read_page() {
                Ok(true) => continue,
                Ok(false) | Err(_) => return None,
            }
        }
    }

    fn read_page(&mut self) -> Result<bool, &'static str> {
        let mut hdr = [0u8; 27];
        if !self.sync_ogg_magic(&mut hdr[..4])? {
            return Ok(false);
        }
        if self.source.read_exact(&mut hdr[4..]).is_err() {
            return Ok(false);
        }
        if hdr[4] != 0 {
            return Err("unsupported Ogg version");
        }
        let header_type = hdr[5];
        let seg_count = hdr[26] as usize;
        let mut seg_table = [0u8; OGG_MAX_PAGE_SEGMENTS];
        if self.source.read_exact(&mut seg_table[..seg_count]).is_err() {
            return Ok(false);
        }
        let body_len: usize = seg_table[..seg_count].iter().map(|&s| s as usize).sum();
        self.page_buf.resize(body_len, 0);
        if self.source.read_exact(&mut self.page_buf).is_err() {
            return Ok(false);
        }
        if (header_type & 0x01) == 0 {
            self.partial.clear();
        }
        let mut pos = 0usize;
        for &lacing in &seg_table[..seg_count] {
            let seg_len = lacing as usize;
            self.partial
                .extend_from_slice(&self.page_buf[pos..pos + seg_len]);
            pos += seg_len;
            if lacing < 255 {
                let pkt = std::mem::take(&mut self.partial);
                if pkt.len() >= 19 && &pkt[..8] == b"OpusHead" {
                    self.channels = pkt[9];
                    self.pre_skip = u16::from_le_bytes([pkt[10], pkt[11]]);
                    let sr = u32::from_le_bytes([pkt[12], pkt[13], pkt[14], pkt[15]]);
                    self.sample_rate = if sr == 0 { OGG_OPUS_SAMPLE_RATE } else { sr };
                    self.seen_head = true;
                } else if pkt.len() >= 8 && &pkt[..8] == b"OpusTags" {
                } else if !pkt.is_empty() {
                    self.pending.push_back(pkt);
                }
            }
        }
        Ok(true)
    }

    fn sync_ogg_magic(&mut self, magic: &mut [u8]) -> Result<bool, &'static str> {
        let mut filled = 0usize;
        while filled < 4 {
            match self.source.read(&mut magic[filled..4]) {
                Ok(0) => return Ok(false),
                Ok(n) => filled += n,
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                Err(_) => return Err("ogg read failed"),
            }
        }
        if magic == b"OggS" {
            return Ok(true);
        }
        let mut byte = [0u8; 1];
        for _ in 0..65536 {
            match self.source.read(&mut byte) {
                Ok(0) => return Ok(false),
                Ok(_) => {
                    magic.copy_within(1..4, 0);
                    magic[3] = byte[0];
                    if magic == b"OggS" {
                        return Ok(true);
                    }
                }
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                Err(_) => return Err("ogg read failed"),
            }
        }
        Err("ogg sync pattern not found")
    }
}

pub(crate) struct OggOpusWriter {
    sink: MediaSink,
    serial: u32,
    page_seq: u32,
    granule_pos: u64,
    pending: Option<(Vec<u8>, u64)>,
    page_buf: Vec<u8>,
}

impl OggOpusWriter {
    pub(crate) fn new(channels: u8) -> Self {
        let mut writer = Self {
            sink: MediaSink::Memory(Vec::with_capacity(4096)),
            serial: 0x4747_4f50,
            page_seq: 0,
            granule_pos: 0,
            pending: None,
            page_buf: Vec::with_capacity(4096),
        };
        let _ = writer.write_headers(channels);
        writer
    }

    pub(crate) fn new_file(file: File, channels: u8) -> io::Result<Self> {
        let mut writer = Self {
            sink: MediaSink::File(BufWriter::new(file)),
            serial: 0x4747_4f50,
            page_seq: 0,
            granule_pos: 0,
            pending: None,
            page_buf: Vec::with_capacity(4096),
        };
        writer.write_headers(channels)?;
        Ok(writer)
    }

    fn write_headers(&mut self, channels: u8) -> io::Result<()> {
        let ch = if channels == 0 { 1 } else { channels };
        let mut head = [0u8; 19];
        head[0..8].copy_from_slice(b"OpusHead");
        head[8] = 1;
        head[9] = ch;
        head[10..12].copy_from_slice(&OGG_OPUS_PRE_SKIP.to_le_bytes());
        head[12..16].copy_from_slice(&OGG_OPUS_SAMPLE_RATE.to_le_bytes());
        head[16..18].copy_from_slice(&0i16.to_le_bytes());
        head[18] = 0;
        self.write_packet_pages(&head, 0, true, false)?;

        let vendor = b"GoyGram";
        let mut tags = Vec::with_capacity(16 + vendor.len());
        tags.extend_from_slice(b"OpusTags");
        tags.extend_from_slice(&(vendor.len() as u32).to_le_bytes());
        tags.extend_from_slice(vendor);
        tags.extend_from_slice(&0u32.to_le_bytes());
        self.write_packet_pages(&tags, 0, false, false)?;
        Ok(())
    }

    pub(crate) fn write_packet(&mut self, opus: &[u8], samples_48k: u64) -> io::Result<()> {
        if let Some((prev, prev_samples)) = self.pending.take() {
            self.granule_pos = self.granule_pos.saturating_add(prev_samples);
            let granule = self.granule_pos;
            self.write_packet_pages(&prev, granule, false, false)?;
        }
        let step = if samples_48k == 0 {
            OGG_DEFAULT_FRAME_SAMPLES
        } else {
            samples_48k
        };
        self.pending = Some((opus.to_vec(), step));
        Ok(())
    }

    fn flush_eos(&mut self) -> io::Result<()> {
        if let Some((last, last_samples)) = self.pending.take() {
            self.granule_pos = self.granule_pos.saturating_add(last_samples);
            let granule = self.granule_pos;
            self.write_packet_pages(&last, granule, false, true)?;
        } else {
            let granule = self.granule_pos;
            self.write_raw_page(0x04, granule, &[], &[])?;
        }
        Ok(())
    }

    pub(crate) fn finish(mut self) -> Vec<u8> {
        let _ = self.flush_eos();
        match self.sink {
            MediaSink::Memory(buf) => buf,
            MediaSink::File(mut w) => {
                let _ = w.flush();
                Vec::new()
            }
        }
    }

    pub(crate) fn finish_file(mut self) -> io::Result<()> {
        self.flush_eos()?;
        match self.sink {
            MediaSink::File(mut w) => w.flush(),
            MediaSink::Memory(_) => Ok(()),
        }
    }

    fn write_packet_pages(
        &mut self,
        packet: &[u8],
        granule_pos: u64,
        is_bos: bool,
        is_eos: bool,
    ) -> io::Result<()> {
        let total_full = packet.len() / 255;
        let rem = (packet.len() % 255) as u8;
        let total_segments = total_full + 1;
        let mut seg_idx = 0usize;
        let mut byte_pos = 0usize;
        let mut seg_buf = [0u8; OGG_MAX_PAGE_SEGMENTS];

        while seg_idx < total_segments {
            let remaining_segs = total_segments - seg_idx;
            let count = remaining_segs.min(OGG_MAX_PAGE_SEGMENTS);
            let mut body_len = 0usize;
            for i in 0..count {
                let is_final_seg = seg_idx + i + 1 == total_segments;
                let s = if is_final_seg { rem } else { 255 };
                seg_buf[i] = s;
                body_len += s as usize;
            }
            let is_first_page = seg_idx == 0;
            let is_last_page = seg_idx + count == total_segments;
            let mut flags = 0u8;
            if !is_first_page {
                flags |= 0x01;
            }
            if is_first_page && is_bos {
                flags |= 0x02;
            }
            if is_last_page && is_eos {
                flags |= 0x04;
            }
            let page_granule = if is_last_page { granule_pos } else { u64::MAX };
            self.write_raw_page(
                flags,
                page_granule,
                &seg_buf[..count],
                &packet[byte_pos..byte_pos + body_len],
            )?;
            byte_pos += body_len;
            seg_idx += count;
        }
        Ok(())
    }

    fn write_raw_page(
        &mut self,
        header_type: u8,
        granule_pos: u64,
        segments: &[u8],
        body: &[u8],
    ) -> io::Result<()> {
        self.page_buf.clear();
        self.page_buf.reserve(27 + segments.len() + body.len());
        self.page_buf.extend_from_slice(b"OggS");
        self.page_buf.push(0);
        self.page_buf.push(header_type);
        self.page_buf.extend_from_slice(&granule_pos.to_le_bytes());
        self.page_buf.extend_from_slice(&self.serial.to_le_bytes());
        self.page_buf
            .extend_from_slice(&self.page_seq.to_le_bytes());
        self.page_buf.extend_from_slice(&[0u8; 4]);
        self.page_buf.push(segments.len() as u8);
        self.page_buf.extend_from_slice(segments);
        self.page_buf.extend_from_slice(body);
        let crc = ogg_crc32(&self.page_buf);
        self.page_buf[22..26].copy_from_slice(&crc.to_le_bytes());
        self.page_seq = self.page_seq.wrapping_add(1);
        self.sink.write_all(&self.page_buf)
    }
}

pub(crate) fn split_annex_b_nals(data: &[u8]) -> Vec<&[u8]> {
    let mut nals = Vec::new();
    let len = data.len();
    let mut i = 0usize;
    let mut nal_start: Option<usize> = None;

    while i < len {
        let sc_len = if i + 4 <= len
            && data[i] == 0
            && data[i + 1] == 0
            && data[i + 2] == 0
            && data[i + 3] == 1
        {
            4
        } else if i + 3 <= len && data[i] == 0 && data[i + 1] == 0 && data[i + 2] == 1 {
            3
        } else {
            0
        };
        if sc_len > 0 {
            if let Some(start) = nal_start {
                if start < i {
                    nals.push(&data[start..i]);
                }
            }
            i += sc_len;
            nal_start = Some(i);
        } else {
            i += 1;
        }
    }
    if let Some(start) = nal_start {
        if start < len {
            nals.push(&data[start..]);
        }
    }
    nals
}

pub(crate) struct IvfReader {
    source: MediaSource,
    fourcc: [u8; 4],
    width: u16,
    height: u16,
    fps_num: u32,
    fps_den: u32,
    frame_count: u32,
}

impl IvfReader {
    pub(crate) fn from_slice(data: &[u8]) -> Result<Self, &'static str> {
        Self::init(MediaSource::Memory(Cursor::new(data.to_vec())))
    }

    pub(crate) fn from_file(file: File) -> Result<Self, &'static str> {
        Self::init(MediaSource::File(BufReader::new(file)))
    }

    fn init(mut source: MediaSource) -> Result<Self, &'static str> {
        let mut hdr = [0u8; 32];
        source
            .read_exact(&mut hdr)
            .map_err(|_| "truncated IVF header")?;
        if &hdr[0..4] != b"DKIF" {
            return Err("invalid IVF signature");
        }
        let version = u16::from_le_bytes([hdr[4], hdr[5]]);
        if version != 0 {
            return Err("unsupported IVF version");
        }
        let header_len = u16::from_le_bytes([hdr[6], hdr[7]]) as usize;
        if header_len < 32 {
            return Err("invalid IVF header length");
        }
        if header_len > 32 {
            let mut skip = vec![0u8; header_len - 32];
            source
                .read_exact(&mut skip)
                .map_err(|_| "truncated IVF extended header")?;
        }
        let mut fourcc = [0u8; 4];
        fourcc.copy_from_slice(&hdr[8..12]);
        Ok(Self {
            source,
            fourcc,
            width: u16::from_le_bytes([hdr[12], hdr[13]]),
            height: u16::from_le_bytes([hdr[14], hdr[15]]),
            fps_num: u32::from_le_bytes([hdr[16], hdr[17], hdr[18], hdr[19]]),
            fps_den: u32::from_le_bytes([hdr[20], hdr[21], hdr[22], hdr[23]]),
            frame_count: u32::from_le_bytes([hdr[24], hdr[25], hdr[26], hdr[27]]),
        })
    }

    pub(crate) fn fourcc(&self) -> [u8; 4] {
        self.fourcc
    }

    pub(crate) fn width(&self) -> u16 {
        self.width
    }

    pub(crate) fn height(&self) -> u16 {
        self.height
    }

    pub(crate) fn fps_num(&self) -> u32 {
        self.fps_num
    }

    pub(crate) fn fps_den(&self) -> u32 {
        self.fps_den
    }

    pub(crate) fn frame_count(&self) -> u32 {
        self.frame_count
    }

    pub(crate) fn next_frame(&mut self) -> Option<(u64, Vec<u8>)> {
        let mut fh = [0u8; 12];
        if self.source.read_exact(&mut fh).is_err() {
            return None;
        }
        let size = u32::from_le_bytes([fh[0], fh[1], fh[2], fh[3]]) as usize;
        if size > IVF_MAX_FRAME_SIZE {
            return None;
        }
        let pts = u64::from_le_bytes([fh[4], fh[5], fh[6], fh[7], fh[8], fh[9], fh[10], fh[11]]);
        let mut frame = vec![0u8; size];
        if self.source.read_exact(&mut frame).is_err() {
            return None;
        }
        Some((pts, frame))
    }
}

pub(crate) struct IvfWriter {
    sink: MediaSink,
    frame_count: u32,
}

impl IvfWriter {
    pub(crate) fn new(
        fourcc: [u8; 4],
        width: u16,
        height: u16,
        fps_num: u32,
        fps_den: u32,
    ) -> Self {
        let mut writer = Self {
            sink: MediaSink::Memory(Vec::with_capacity(4096)),
            frame_count: 0,
        };
        let hdr = Self::build_header(fourcc, width, height, fps_num, fps_den);
        let _ = writer.sink.write_all(&hdr);
        writer
    }

    pub(crate) fn new_file(
        file: File,
        fourcc: [u8; 4],
        width: u16,
        height: u16,
        fps_num: u32,
        fps_den: u32,
    ) -> io::Result<Self> {
        let mut writer = Self {
            sink: MediaSink::File(BufWriter::new(file)),
            frame_count: 0,
        };
        let hdr = Self::build_header(fourcc, width, height, fps_num, fps_den);
        writer.sink.write_all(&hdr)?;
        Ok(writer)
    }

    fn build_header(
        fourcc: [u8; 4],
        width: u16,
        height: u16,
        fps_num: u32,
        fps_den: u32,
    ) -> [u8; 32] {
        let mut hdr = [0u8; 32];
        hdr[0..4].copy_from_slice(b"DKIF");
        hdr[4..6].copy_from_slice(&0u16.to_le_bytes());
        hdr[6..8].copy_from_slice(&32u16.to_le_bytes());
        hdr[8..12].copy_from_slice(&fourcc);
        hdr[12..14].copy_from_slice(&width.to_le_bytes());
        hdr[14..16].copy_from_slice(&height.to_le_bytes());
        hdr[16..20].copy_from_slice(&fps_num.to_le_bytes());
        hdr[20..24].copy_from_slice(&fps_den.to_le_bytes());
        hdr[24..28].copy_from_slice(&0u32.to_le_bytes());
        hdr[28..32].copy_from_slice(&0u32.to_le_bytes());
        hdr
    }

    pub(crate) fn write_frame(&mut self, pts: u64, data: &[u8]) -> io::Result<()> {
        let size = u32::try_from(data.len())
            .map_err(|_| io::Error::new(io::ErrorKind::InvalidInput, "IVF frame too large"))?;
        let mut fh = [0u8; 12];
        fh[0..4].copy_from_slice(&size.to_le_bytes());
        fh[4..12].copy_from_slice(&pts.to_le_bytes());
        self.sink.write_all(&fh)?;
        self.sink.write_all(data)?;
        self.frame_count = self.frame_count.saturating_add(1);
        Ok(())
    }

    pub(crate) fn finish(self) -> Vec<u8> {
        let count = self.frame_count;
        match self.sink {
            MediaSink::Memory(mut buf) => {
                if buf.len() >= 28 {
                    buf[24..28].copy_from_slice(&count.to_le_bytes());
                }
                buf
            }
            MediaSink::File(mut w) => {
                let _ = w.flush();
                if w.seek(SeekFrom::Start(24)).is_ok() {
                    let _ = w.write_all(&count.to_le_bytes());
                    let _ = w.flush();
                }
                Vec::new()
            }
        }
    }

    pub(crate) fn finish_file(self) -> io::Result<()> {
        let count = self.frame_count;
        match self.sink {
            MediaSink::File(mut w) => {
                w.flush()?;
                if w.seek(SeekFrom::Start(24)).is_ok() {
                    w.write_all(&count.to_le_bytes())?;
                    w.flush()?;
                }
                Ok(())
            }
            MediaSink::Memory(_) => Ok(()),
        }
    }
}

#[cfg(unix)]
mod opus_dl {
    use std::ffi::c_void;
    use std::ptr;
    use std::sync::OnceLock;

    const OPUS_APPLICATION_VOIP: i32 = 2048;
    const OPUS_MAX_PACKET_BYTES: usize = 4000;

    type OpusEncoderCreate = unsafe extern "C" fn(
        fs: i32,
        channels: i32,
        application: i32,
        error: *mut i32,
    ) -> *mut c_void;
    type OpusEncode = unsafe extern "C" fn(
        st: *mut c_void,
        pcm: *const i16,
        frame_size: i32,
        data: *mut u8,
        max_data_bytes: i32,
    ) -> i32;
    type OpusEncoderDestroy = unsafe extern "C" fn(st: *mut c_void);
    type OpusDecoderCreate =
        unsafe extern "C" fn(fs: i32, channels: i32, error: *mut i32) -> *mut c_void;
    type OpusDecode = unsafe extern "C" fn(
        st: *mut c_void,
        data: *const u8,
        len: i32,
        pcm: *mut i16,
        frame_size: i32,
        decode_fec: i32,
    ) -> i32;
    type OpusDecoderDestroy = unsafe extern "C" fn(st: *mut c_void);

    #[derive(Copy, Clone)]
    struct OpusApi {
        encoder_create: OpusEncoderCreate,
        encode: OpusEncode,
        encoder_destroy: OpusEncoderDestroy,
        decoder_create: OpusDecoderCreate,
        decode: OpusDecode,
        decoder_destroy: OpusDecoderDestroy,
    }

    unsafe impl Send for OpusApi {}
    unsafe impl Sync for OpusApi {}

    static OPUS_API: OnceLock<Option<OpusApi>> = OnceLock::new();

    #[cfg(target_os = "macos")]
    const LIB_NAMES: &[&[u8]] = &[
        b"libopus.0.dylib\0",
        b"libopus.dylib\0",
        b"/opt/homebrew/lib/libopus.dylib\0",
        b"/usr/local/lib/libopus.dylib\0",
    ];

    #[cfg(not(target_os = "macos"))]
    const LIB_NAMES: &[&[u8]] = &[b"libopus.so.0\0", b"libopus.so\0"];

    unsafe fn load_sym<T>(handle: *mut c_void, name: &[u8]) -> Option<T> {
        let sym = libc::dlsym(handle, name.as_ptr().cast());
        if sym.is_null() {
            None
        } else {
            Some(std::mem::transmute_copy::<*mut c_void, T>(&sym))
        }
    }

    fn load_api() -> Option<OpusApi> {
        *OPUS_API.get_or_init(|| unsafe {
            for &lib in LIB_NAMES {
                let handle = libc::dlopen(lib.as_ptr().cast(), libc::RTLD_NOW | libc::RTLD_LOCAL);
                if handle.is_null() {
                    continue;
                }
                let api = (|| -> Option<OpusApi> {
                    Some(OpusApi {
                        encoder_create: load_sym(handle, b"opus_encoder_create\0")?,
                        encode: load_sym(handle, b"opus_encode\0")?,
                        encoder_destroy: load_sym(handle, b"opus_encoder_destroy\0")?,
                        decoder_create: load_sym(handle, b"opus_decoder_create\0")?,
                        decode: load_sym(handle, b"opus_decode\0")?,
                        decoder_destroy: load_sym(handle, b"opus_decoder_destroy\0")?,
                    })
                })();
                if api.is_some() {
                    return api;
                }
                libc::dlclose(handle);
            }
            None
        })
    }

    pub(crate) struct OpusCodec {
        api: OpusApi,
        enc: *mut c_void,
        dec: *mut c_void,
        channels: usize,
    }

    unsafe impl Send for OpusCodec {}
    unsafe impl Sync for OpusCodec {}

    impl OpusCodec {
        pub(crate) fn available() -> bool {
            load_api().is_some()
        }

        pub(crate) fn new(sample_rate: i32, channels: i32) -> Result<Self, &'static str> {
            if !matches!(sample_rate, 8000 | 12000 | 16000 | 24000 | 48000) {
                return Err("unsupported opus sample rate");
            }
            if channels != 1 && channels != 2 {
                return Err("unsupported opus channel count");
            }
            let api = load_api().ok_or("libopus shared library not available")?;
            let mut enc_err = 0i32;
            let enc = unsafe {
                (api.encoder_create)(sample_rate, channels, OPUS_APPLICATION_VOIP, &mut enc_err)
            };
            if enc.is_null() || enc_err != 0 {
                if !enc.is_null() {
                    unsafe { (api.encoder_destroy)(enc) };
                }
                return Err("opus_encoder_create failed");
            }
            let mut dec_err = 0i32;
            let dec = unsafe { (api.decoder_create)(sample_rate, channels, &mut dec_err) };
            if dec.is_null() || dec_err != 0 {
                if !dec.is_null() {
                    unsafe { (api.decoder_destroy)(dec) };
                }
                unsafe { (api.encoder_destroy)(enc) };
                return Err("opus_decoder_create failed");
            }
            Ok(Self {
                api,
                enc,
                dec,
                channels: channels as usize,
            })
        }

        pub(crate) fn encode_pcm16(
            &mut self,
            pcm: &[i16],
            out: &mut Vec<u8>,
        ) -> Result<usize, &'static str> {
            if pcm.is_empty() || pcm.len() % self.channels != 0 {
                return Err("invalid pcm frame length");
            }
            let frame_size =
                i32::try_from(pcm.len() / self.channels).map_err(|_| "pcm frame too large")?;
            out.resize(OPUS_MAX_PACKET_BYTES, 0);
            let written = unsafe {
                (self.api.encode)(
                    self.enc,
                    pcm.as_ptr(),
                    frame_size,
                    out.as_mut_ptr(),
                    OPUS_MAX_PACKET_BYTES as i32,
                )
            };
            if written < 0 {
                out.clear();
                return Err("opus_encode failed");
            }
            let n = written as usize;
            out.truncate(n);
            Ok(n)
        }

        pub(crate) fn decode_pcm16(
            &mut self,
            opus: &[u8],
            frame_samples: usize,
            out: &mut Vec<i16>,
        ) -> Result<usize, &'static str> {
            if frame_samples == 0 {
                return Err("invalid frame_samples");
            }
            let frame_size = i32::try_from(frame_samples).map_err(|_| "frame_samples too large")?;
            let opus_len = i32::try_from(opus.len()).map_err(|_| "opus packet too large")?;
            let total_samples = frame_samples
                .checked_mul(self.channels)
                .ok_or("pcm output overflow")?;
            out.resize(total_samples, 0);
            let data_ptr = if opus.is_empty() {
                ptr::null()
            } else {
                opus.as_ptr()
            };
            let decoded = unsafe {
                (self.api.decode)(
                    self.dec,
                    data_ptr,
                    opus_len,
                    out.as_mut_ptr(),
                    frame_size,
                    0,
                )
            };
            if decoded < 0 {
                out.clear();
                return Err("opus_decode failed");
            }
            let n = decoded as usize;
            out.truncate(n * self.channels);
            Ok(n)
        }
    }

    impl Drop for OpusCodec {
        fn drop(&mut self) {
            unsafe {
                if !self.enc.is_null() {
                    (self.api.encoder_destroy)(self.enc);
                    self.enc = ptr::null_mut();
                }
                if !self.dec.is_null() {
                    (self.api.decoder_destroy)(self.dec);
                    self.dec = ptr::null_mut();
                }
            }
        }
    }
}

#[cfg(not(unix))]
mod opus_dl {
    pub(crate) struct OpusCodec;

    impl OpusCodec {
        pub(crate) fn available() -> bool {
            false
        }

        pub(crate) fn new(_sample_rate: i32, _channels: i32) -> Result<Self, &'static str> {
            Err("libopus dlopen not supported on this platform")
        }

        pub(crate) fn encode_pcm16(
            &mut self,
            _pcm: &[i16],
            _out: &mut Vec<u8>,
        ) -> Result<usize, &'static str> {
            Err("libopus dlopen not supported on this platform")
        }

        pub(crate) fn decode_pcm16(
            &mut self,
            _opus: &[u8],
            _frame_samples: usize,
            _out: &mut Vec<i16>,
        ) -> Result<usize, &'static str> {
            Err("libopus dlopen not supported on this platform")
        }
    }
}

pub(crate) use opus_dl::OpusCodec;
