use pyo3::prelude::*;
use pyo3::types::PyDict;
use std::borrow::Cow;

fn py_space(c: char) -> bool {
    matches!(c, '\u{1c}'..='\u{1f}') || c.is_whitespace()
}

fn space(b: u8) -> bool {
    b.is_ascii_whitespace() || matches!(b, 0x0b | 0x1c..=0x1f)
}

fn named(table: &Bound<'_, PyDict>, name: &str) -> Option<Option<String>> {
    match table.get_item(name).ok()? {
        Some(value) => Some(Some(value.extract().ok()?)),
        None => Some(None),
    }
}

fn number(value: u32) -> Option<char> {
    const C1: [char; 32] = [
        '€', '\u{81}', '‚', 'ƒ', '„', '…', '†', '‡', 'ˆ', '‰', 'Š', '‹', 'Œ', '\u{8d}', 'Ž',
        '\u{8f}', '\u{90}', '‘', '’', '“', '”', '•', '–', '—', '˜', '™', 'š', '›', 'œ', '\u{9d}',
        'ž', 'Ÿ',
    ];
    match value {
        0 => Some('�'),
        1..=8 | 11 | 14..=31 | 127 | 0xfdd0..=0xfdef => None,
        128..=159 => Some(C1[(value - 128) as usize]),
        0xd800..=0xdfff | 0x110000.. => Some('�'),
        _ if value & 0xffff >= 0xfffe => None,
        _ => char::from_u32(value),
    }
}

fn numeric(rest: &str, attribute: bool) -> Option<Option<(usize, Option<char>)>> {
    let radix = if rest
        .as_bytes()
        .get(1)
        .is_some_and(|x| matches!(x, b'x' | b'X'))
    {
        16
    } else {
        10
    };
    let start = if radix == 16 { 2 } else { 1 };
    let mut end = start;
    for &byte in rest.as_bytes().get(start..).unwrap_or_default() {
        if (radix == 16 && byte.is_ascii_hexdigit()) || (radix == 10 && byte.is_ascii_digit()) {
            end += 1;
        } else {
            break;
        }
    }
    let semi = rest.as_bytes().get(end) == Some(&b';');
    if end == start || (attribute && !semi) {
        return Some(None);
    }
    let digits = &rest[start..end];
    if digits.len() > 64 {
        return None;
    }
    let value = u32::from_str_radix(digits, radix).unwrap_or(u32::MAX);
    Some(Some((end + usize::from(semi), number(value))))
}

fn unescape<'a>(raw: &'a str, table: &Bound<'_, PyDict>, attribute: bool) -> Option<Cow<'a, str>> {
    let Some(mut amp) = raw.find('&') else {
        return Some(Cow::Borrowed(raw));
    };
    let mut output = String::with_capacity(raw.len());
    let mut start = 0;
    loop {
        output.push_str(&raw[start..amp]);
        let rest = &raw[amp + 1..];
        let mut consumed = 0;
        if rest.starts_with('#') {
            if let Some((width, value)) = numeric(rest, attribute)? {
                if let Some(value) = value {
                    output.push(value);
                }
                consumed = width;
            }
        } else if attribute {
            let bytes = rest.as_bytes();
            if bytes.first().is_some_and(u8::is_ascii_alphabetic) {
                let width = bytes
                    .iter()
                    .take_while(|c| c.is_ascii_alphanumeric())
                    .count();
                if width >= 2 && bytes.get(width) == Some(&b';') {
                    let key = &rest[..=width];
                    if let Some(value) = named(table, key)? {
                        output.push_str(&value);
                        consumed = width + 1;
                    } else {
                        for i in (2..=width).rev() {
                            if let Some(value) = named(table, &rest[..i])? {
                                output.push_str(&value);
                                consumed = i;
                                break;
                            }
                        }
                    }
                }
            }
        } else {
            let mut width = 0;
            for &byte in rest.as_bytes().iter().take(32) {
                if matches!(
                    byte,
                    b'\t' | b'\n' | 0x0c | b' ' | b'<' | b'&' | b'#' | b';'
                ) {
                    break;
                }
                if !byte.is_ascii() {
                    return None;
                }
                width += 1;
            }
            if width != 0 {
                if rest.as_bytes().get(width) == Some(&b';') {
                    width += 1;
                }
                for i in (2..=width).rev() {
                    if let Some(value) = named(table, &rest[..i])? {
                        output.push_str(&value);
                        consumed = i;
                        break;
                    }
                }
            }
        }
        if consumed == 0 {
            output.push('&');
        }
        start = amp + 1 + consumed;
        match raw[start..].find('&') {
            Some(index) => amp = start + index,
            None => break,
        }
    }
    output.push_str(&raw[start..]);
    Some(Cow::Owned(output))
}

fn attr<'a>(
    raw: &'a str,
    key: &str,
    default: &'a str,
    table: &Bound<'_, PyDict>,
) -> Option<Cow<'a, str>> {
    let mut value = default;
    let bytes = raw.as_bytes();
    let mut pos = 0;
    while pos < bytes.len() {
        if space(bytes[pos]) || bytes[pos] == b'=' {
            pos += 1;
            continue;
        }
        let start = pos;
        while pos < bytes.len() && !space(bytes[pos]) && bytes[pos] != b'=' {
            if !bytes[pos].is_ascii() {
                return None;
            }
            pos += 1;
        }
        let name = &raw[start..pos];
        let mut end = pos;
        while bytes.get(end).is_some_and(|x| space(*x)) {
            end += 1;
        }
        let mut candidate = "";
        if bytes.get(end) == Some(&b'=') {
            end += 1;
            while bytes.get(end).is_some_and(|x| space(*x)) {
                end += 1;
            }
            if let Some(&first) = bytes.get(end) {
                if matches!(first, b'"' | b'\'') {
                    let quote = end;
                    if let Some(width) = bytes[quote + 1..].iter().position(|&x| x == first) {
                        candidate = &raw[quote + 1..quote + 1 + width];
                        pos = quote + width + 2;
                    } else {
                        return None;
                    }
                } else {
                    let start = end;
                    while end < bytes.len() && !space(bytes[end]) {
                        if !bytes[end].is_ascii() {
                            return None;
                        }
                        end += 1;
                    }
                    candidate = &raw[start..end];
                    pos = end;
                }
            }
        }
        if name.eq_ignore_ascii_case(key) {
            value = candidate;
        }
    }
    unescape(value, table, true)
}

fn markup_id(raw: &str, positive: bool) -> Option<Option<i64>> {
    if !raw.is_ascii() || raw.bytes().any(|c| matches!(c, b'_' | 0x1c..=0x1f)) {
        return None;
    }
    Some(
        raw.trim_matches(py_space)
            .parse::<i64>()
            .ok()
            .filter(|&id| id != 0 && (!positive || id > 0)),
    )
}

enum Data {
    None,
    Language(String),
    Collapsed,
    Url(String),
    User(i64),
    Emoji(i64),
}

struct Style {
    kind: &'static str,
    data: Data,
}

struct Frame {
    name: String,
    start: usize,
    style: Option<Style>,
}

struct Parse {
    text: String,
    width: usize,
    content_end: usize,
    stack: Vec<Frame>,
    pre: Option<usize>,
    entities: Vec<(usize, usize, Style)>,
}

impl Parse {
    fn text(&mut self, chunk: &str, table: &Bound<'_, PyDict>) -> Option<()> {
        let chunk = unescape(chunk, table, false)?;
        let visible = chunk.trim_end_matches(py_space);
        let content = visible.encode_utf16().count();
        if content != 0 {
            self.content_end = self.width + content;
        }
        self.width += content + chunk[visible.len()..].encode_utf16().count();
        self.text.push_str(&chunk);
        Some(())
    }

    fn close(&mut self) {
        if self.pre == Some(self.stack.len() - 1) {
            self.pre = None;
        }
        let frame = self.stack.pop().unwrap();
        if frame.start < self.content_end {
            if let Some(style) = frame.style {
                self.entities
                    .push((frame.start, self.content_end - frame.start, style));
            }
        }
    }

    fn tag(
        &mut self,
        tag: String,
        raw: &str,
        closing: bool,
        self_closing: bool,
        table: &Bound<'_, PyDict>,
    ) -> Option<()> {
        if closing {
            if let Some(index) = self.stack.iter().rposition(|frame| frame.name == tag) {
                while self.stack.len() > index {
                    self.close();
                }
            }
            return Some(());
        }
        if tag == "br" {
            self.text.push('\n');
            self.width += 1;
            return Some(());
        }
        if self_closing {
            return Some(());
        }
        if let Some(index) = self.pre {
            if tag == "code" {
                if let Some(language) = attr(raw, "class", "", table)?.strip_prefix("language-") {
                    self.stack[index].style.as_mut().unwrap().data =
                        Data::Language(language.into());
                }
            }
            return Some(());
        }
        let mut data = Data::None;
        let kind = match tag.as_str() {
            "b" | "strong" => "messageEntityBold",
            "i" | "em" => "messageEntityItalic",
            "u" | "ins" => "messageEntityUnderline",
            "s" | "del" | "strike" => "messageEntityStrike",
            "code" => "messageEntityCode",
            "spoiler" | "tg-spoiler" => "messageEntitySpoiler",
            "span"
                if attr(raw, "class", "", table)?
                    .split(py_space)
                    .any(|x| x == "tg-spoiler") =>
            {
                "messageEntitySpoiler"
            }
            "pre" => {
                self.pre = Some(self.stack.len());
                data = Data::Language(
                    attr(raw, "class", "", table)?
                        .strip_prefix("language-")
                        .unwrap_or("")
                        .into(),
                );
                "messageEntityPre"
            }
            "blockquote" | "quote" => {
                if tag == "blockquote"
                    && !attr(raw, "expandable", "false", table)?.eq_ignore_ascii_case("false")
                {
                    data = Data::Collapsed;
                }
                "messageEntityBlockquote"
            }
            "tg-emoji" => {
                if let Some(id) = markup_id(&attr(raw, "emoji-id", "", table)?, false)? {
                    data = Data::Emoji(id);
                    "messageEntityCustomEmoji"
                } else {
                    ""
                }
            }
            "a" => {
                let href = attr(raw, "href", "", table)?;
                if let Some(id) = href.strip_prefix("tg://user?id=") {
                    if let Some(id) = markup_id(id, true)? {
                        data = Data::User(id);
                        "inputMessageEntityMentionName"
                    } else {
                        ""
                    }
                } else if let Some(id) = href.strip_prefix("tg://emoji?id=") {
                    if let Some(id) = markup_id(id, false)? {
                        data = Data::Emoji(id);
                        "messageEntityCustomEmoji"
                    } else {
                        ""
                    }
                } else if !href.is_empty() {
                    data = Data::Url(href.into_owned());
                    "messageEntityTextUrl"
                } else {
                    ""
                }
            }
            _ => return Some(()),
        };
        let style = (!kind.is_empty()).then_some(Style { kind, data });
        self.stack.push(Frame {
            name: tag,
            start: self.width,
            style,
        });
        Some(())
    }
}

fn parse(src: &str, table: &Bound<'_, PyDict>) -> Option<Parse> {
    let (tokens, tail) = crate::html_lexer::html_lex(src)?;
    let mut parse = Parse {
        text: String::with_capacity(src.len()),
        width: 0,
        content_end: 0,
        stack: Vec::new(),
        pre: None,
        entities: Vec::new(),
    };
    for (text, tag, raw, closing, self_closing) in tokens {
        parse.text(text, table)?;
        parse.tag(tag, raw, closing, self_closing, table)?;
    }
    parse.text(tail, table)?;
    while !parse.stack.is_empty() {
        parse.close();
    }
    Some(parse)
}

type Output = Option<(String, Vec<Py<PyDict>>)>;
#[pyfunction]
pub fn html_parse_entities(
    py: Python<'_>,
    src: &str,
    names: &Bound<'_, PyDict>,
) -> PyResult<Output> {
    let Some(parse) = parse(src, names) else {
        return Ok(None);
    };
    let mut entities = Vec::with_capacity(parse.entities.len());
    for (offset, length, entity) in parse.entities {
        let dict = PyDict::new(py);
        dict.set_item("_", entity.kind)?;
        match entity.data {
            Data::None => (),
            Data::Language(value) => dict.set_item("language", value)?,
            Data::Collapsed => dict.set_item("collapsed", true)?,
            Data::Url(value) => dict.set_item("url", value)?,
            Data::User(value) => dict.set_item("user_id", value)?,
            Data::Emoji(value) => dict.set_item("document_id", value)?,
        }
        dict.set_item("offset", offset)?;
        dict.set_item("length", length)?;
        entities.push(dict.unbind());
    }
    Ok(Some((parse.text, entities)))
}
