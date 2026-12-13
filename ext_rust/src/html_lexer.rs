pub type Token<'a> = (&'a str, String, &'a str, bool, bool);

fn is_tag_space(c: char) -> bool {
    c.is_whitespace() || matches!(c, '\u{1c}'..='\u{1f}')
}

pub fn html_lex(text: &str) -> (Vec<Token<'_>>, &str) {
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
        while let Some(ch) = text[attr..].chars().next() {
            if ch.is_alphanumeric() || matches!(ch, '-' | '_') {
                attr += ch.len_utf8();
            } else {
                break;
            }
        }
        let Some(separator) = text[attr..].chars().next() else {
            break;
        };
        if !matches!(separator, '/' | '>') && !is_tag_space(separator) {
            continue;
        }
        let mut end = attr;
        loop {
            match bytes.get(end) {
                None | Some(b'<') => break,
                Some(b'>') => {
                    tokens.push((
                        &text[last..left],
                        text[first..attr].to_lowercase(),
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
    (tokens, &text[last..])
}
