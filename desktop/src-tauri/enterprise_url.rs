// Only the enterprise installer requires an explicit, canonical HTTPS origin.
// This is also compiled by the config unit tests, not by the runtime WebView.
pub fn enterprise_origin(input: &str) -> Option<String> {
    let raw = input.trim();
    let parsed = url::Url::parse(raw).ok()?;
    if parsed.scheme() != "https" || parsed.host_str()?.is_empty() || parsed.port() == Some(0) {
        return None;
    }
    let origin = parsed.origin().ascii_serialization();
    let supplied = raw.strip_suffix('/').unwrap_or(raw);
    // Do not let URL canonicalization silently remove credentials, dot paths or whitespace.
    if supplied.eq_ignore_ascii_case(&origin)
        || (parsed.port().is_none() && supplied.eq_ignore_ascii_case(&format!("{origin}:443")))
    {
        Some(origin)
    } else {
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_an_explicit_https_root_is_suitable_for_shipping() {
        for bad in ["", "192.0.2.10", "http://example.test", "https://user@example.test",
                    "https://example.test:0", "https:example.test", "https://example.test/a/..",
                    "https://example.test/api", "https://example.test?q", "https://example.test/#"] {
            assert!(enterprise_origin(bad).is_none(), "{bad}");
        }
        assert_eq!(enterprise_origin("https://192.0.2.10:443/").as_deref(), Some("https://192.0.2.10"));
        assert_eq!(enterprise_origin("https://example.test:8443").as_deref(), Some("https://example.test:8443"));
    }
}
