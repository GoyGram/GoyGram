use pyo3::prelude::*;

type Token<'a> = (&'a str, String, &'a str, bool, bool);

#[pyfunction]
pub fn html_lex(text: &str) -> Option<(Vec<Token<'_>>, &str)> {
    let bytes = text.as_bytes();
    let mut tokens = Vec::new();
    let mut search = 0;
    let mut last = 0;
    while let Some(offset) = text[search..].find('<') {
        let left = search + offset;
        search = left + 1;
        let closing = bytes.get(search) == Some(&b'/');
        let first = search + usize::from(closing);
        if !bytes.get(first).is_some_and(u8::is_ascii_alphabetic) {
            continue;
        }
        let mut attr = first + 1;
        while let Some(byte) = bytes.get(attr) {
            if byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_') {
                attr += 1;
            } else {
                break;
            }
        }
        let Some(separator) = bytes.get(attr) else {
            break;
        };
        if !separator.is_ascii() {
            return None;
        }
        if !matches!(separator, b'/' | b'>' | b'\t'..=b'\r' | 0x1c..=0x20) {
            continue;
        }
        let mut end = attr;
        loop {
            match bytes.get(end) {
                None | Some(b'<') => break,
                Some(b'>') => {
                    tokens.push((
                        &text[last..left],
                        text[first..attr].to_ascii_lowercase(),
                        &text[attr..end],
                        closing,
                        bytes[end - 1] == b'/',
                    ));
                    search = end + 1;
                    last = search;
                    break;
                }
                Some(quote @ (b'\'' | b'"')) => {
                    let Some(close) = bytes[end + 1..].iter().position(|byte| byte == quote) else {
                        break;
                    };
                    end += close + 2;
                }
                _ => end += 1,
            }
        }
    }
    Some((tokens, &text[last..]))
}
