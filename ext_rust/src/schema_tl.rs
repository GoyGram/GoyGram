use crate::tl_schema::{SchemaInput, TlConstructor, TlFieldDef, TlMethod};
use std::collections::HashMap;

fn whitespace(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

fn line_break(c: char) -> bool {
    matches!(
        c,
        '\n' | '\r' | '\x0b' | '\x0c' | '\x1c'..='\x1e' | '\u{85}' | '\u{2028}' | '\u{2029}'
    )
}

fn field_type(raw: &str, depth: usize) -> Result<TlFieldDef, &'static str> {
    if depth >= 128 {
        return Err("type nesting exceeds native parser limit");
    }
    let raw = raw.trim_matches(whitespace).trim_start_matches('%');
    let mut out = TlFieldDef {
        name: String::new(),
        ftype: String::new(),
        flag_bit: None,
        flags_group: None,
        is_bare: false,
        is_vector: false,
        vector_bare: false,
        vector_inner: None,
        vector_inner_is_vector: false,
    };
    if let Some((bare, inner)) = raw
        .strip_prefix("Vector<")
        .map(|v| (false, v))
        .or_else(|| raw.strip_prefix("vector<").map(|v| (true, v)))
        .and_then(|(bare, v)| v.strip_suffix('>').map(|v| (bare, v)))
    {
        let nested = field_type(inner, depth + 1)?;
        out.ftype = "Vector".to_owned();
        out.is_vector = true;
        out.vector_bare = bare;
        out.vector_inner_is_vector = nested.is_vector;
        out.vector_inner = Some(if nested.is_vector {
            "Vector".to_owned()
        } else {
            nested.ftype
        });
        return Ok(out);
    }
    if let Some((group, rest)) = raw.split_once('.') {
        if group
            .strip_prefix("flags")
            .is_some_and(|n| n.bytes().all(|b| b.is_ascii_digit()))
        {
            if let Some((bit, inner)) = rest.split_once('?') {
                if !bit.is_empty() && !inner.is_empty() && bit.bytes().all(|b| b.is_ascii_digit()) {
                    let mut parsed = field_type(inner, depth + 1)?;
                    parsed.flag_bit = Some(bit.parse().map_err(|_| "flag bit exceeds u32")?);
                    parsed.flags_group = Some(group.to_owned());
                    return Ok(parsed);
                }
            }
        }
    }
    out.is_bare = matches!(raw, "true" | "True");
    out.ftype = if out.is_bare { "true" } else { raw }.to_owned();
    Ok(out)
}

fn parse_part(
    source: &str,
    methods: &mut HashMap<String, TlMethod>,
    constructors: &mut HashMap<String, TlConstructor>,
) -> Result<(), &'static str> {
    let mut in_functions = false;
    for line in source.split(line_break) {
        let line = line.trim_matches(whitespace);
        if line.is_empty() || line.starts_with("//") {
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
        if result.is_empty() {
            continue;
        }
        if !field_text.is_ascii() {
            return Err("non-ASCII TL declaration fields require Python parser");
        }
        let cid =
            u32::from_str_radix(&rest[..cid_len], 16).map_err(|_| "constructor id exceeds u32")?;
        let mut fields = Vec::new();
        let mut has_flags = false;
        for token in field_text
            .split(whitespace)
            .filter(|t| !t.is_empty() && !t.starts_with('{'))
        {
            let Some((name, raw)) = token.split_once(':') else {
                continue;
            };
            let mut f = field_type(raw, 0)?;
            f.name = name.to_owned();
            has_flags |= raw == "#";
            fields.push(f);
        }
        if in_functions {
            methods.insert(
                name.to_owned(),
                TlMethod {
                    cid,
                    fields,
                    has_flags,
                },
            );
        } else {
            constructors.insert(
                name.to_owned(),
                TlConstructor {
                    cid,
                    fields,
                    has_flags,
                },
            );
        }
    }
    Ok(())
}

pub(crate) fn parse(
    api_text: &str,
    layer: u32,
    mtproto_text: Option<&str>,
) -> Result<SchemaInput, &'static str> {
    let mut methods = HashMap::new();
    let mut constructors = HashMap::new();
    if let Some(mtproto) = mtproto_text {
        parse_part(mtproto, &mut methods, &mut constructors)?;
    }
    parse_part(api_text, &mut methods, &mut constructors)?;
    Ok(SchemaInput {
        layer,
        methods,
        constructors,
    })
}
