use std::collections::BTreeMap;
use std::fs::File;
use std::io::{self, Read};
use std::path::Path;

use clap::ValueEnum;
use flate2::read::GzDecoder;
use serde::{Deserialize, Serialize};
use sha1::Digest as _;
use tar::Archive;

/// Placeholder UUID used in sample Minecraft config files that must not be deployed.
pub const PLACEHOLDER_UUID: &str = "00000000-0000-0000-0000-000000000000";

/// Severity level for `server.properties` validation findings.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Severity {
    Error,
    Warning,
}

/// A single validation issue found in `server.properties`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ValidationIssue {
    pub key: String,
    pub severity: Severity,
    pub message: String,
}

/// Supported cryptographic hash algorithms for checksum verification.
#[derive(Debug, Clone, Copy, PartialEq, Eq, ValueEnum)]
pub enum ChecksumAlgo {
    Sha1,
    Sha256,
}

/// Parses a `server.properties` file into a sorted key-value map.
///
/// Handles both LF (`\n`) and CRLF (`\r\n`) line endings, skips blank lines
/// and `#` comment lines, and splits each entry on the first `=`.
pub fn parse_server_properties(content: &str) -> BTreeMap<String, String> {
    let mut props = BTreeMap::new();
    for raw_line in content.lines() {
        let line = raw_line.trim_end_matches('\r').trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        if let Some((key, value)) = line.split_once('=') {
            let k = key.trim();
            if !k.is_empty() {
                props.insert(k.to_string(), value.trim().to_string());
            }
        }
    }
    props
}

/// Validates security and operational settings in parsed `server.properties`.
pub fn validate_server_properties(props: &BTreeMap<String, String>) -> Vec<ValidationIssue> {
    let mut issues = Vec::new();

    match props.get("online-mode").map(String::as_str) {
        Some(val) if val.eq_ignore_ascii_case("true") => {}
        Some(val) => issues.push(ValidationIssue {
            key: "online-mode".to_string(),
            severity: Severity::Error,
            message: format!(
                "online-mode is '{val}'; must be 'true' to enforce Mojang authentication"
            ),
        }),
        None => issues.push(ValidationIssue {
            key: "online-mode".to_string(),
            severity: Severity::Error,
            message: "online-mode is missing; must be set to 'true'".to_string(),
        }),
    }

    if props
        .get("enable-rcon")
        .is_some_and(|v| v.eq_ignore_ascii_case("true"))
    {
        let rcon_pw = props.get("rcon.password").map(|s| s.trim()).unwrap_or("");
        if rcon_pw.is_empty() {
            issues.push(ValidationIssue {
                key: "rcon.password".to_string(),
                severity: Severity::Error,
                message: "enable-rcon is 'true' but rcon.password is missing or empty".to_string(),
            });
        } else {
            issues.push(ValidationIssue {
                key: "enable-rcon".to_string(),
                severity: Severity::Warning,
                message:
                    "enable-rcon is 'true'; ensure rcon.password is strong and port is firewalled"
                        .to_string(),
            });
        }
    }

    let whitelist_enabled = props
        .get("white-list")
        .is_some_and(|v| v.eq_ignore_ascii_case("true"));
    if !whitelist_enabled {
        issues.push(ValidationIssue {
            key: "white-list".to_string(),
            severity: Severity::Warning,
            message:
                "white-list is not enabled ('true'); server is open to any authenticated player"
                    .to_string(),
        });
    } else if !props
        .get("enforce-whitelist")
        .is_some_and(|v| v.eq_ignore_ascii_case("true"))
    {
        issues.push(ValidationIssue {
            key: "enforce-whitelist".to_string(),
            severity: Severity::Warning,
            message: "enforce-whitelist should be 'true' when white-list is enabled".to_string(),
        });
    }

    match props.get("max-players").map(String::as_str) {
        Some(val) => match val.parse::<u32>() {
            Ok(0) => issues.push(ValidationIssue {
                key: "max-players".to_string(),
                severity: Severity::Error,
                message: "max-players must be greater than 0".to_string(),
            }),
            Ok(n) if n > 100 => issues.push(ValidationIssue {
                key: "max-players".to_string(),
                severity: Severity::Warning,
                message: format!("max-players is high ({n}); verify server resources"),
            }),
            Ok(_) => {}
            Err(_) => issues.push(ValidationIssue {
                key: "max-players".to_string(),
                severity: Severity::Error,
                message: format!("max-players '{val}' is not a valid positive integer"),
            }),
        },
        None => issues.push(ValidationIssue {
            key: "max-players".to_string(),
            severity: Severity::Warning,
            message: "max-players is not set".to_string(),
        }),
    }

    match props.get("spawn-protection").map(String::as_str) {
        Some(val) => match val.parse::<u32>() {
            Ok(0) => issues.push(ValidationIssue {
                key: "spawn-protection".to_string(),
                severity: Severity::Warning,
                message: "spawn-protection is 0; spawn area is unprotected".to_string(),
            }),
            Ok(_) => {}
            Err(_) => issues.push(ValidationIssue {
                key: "spawn-protection".to_string(),
                severity: Severity::Error,
                message: format!("spawn-protection '{val}' is not a valid non-negative integer"),
            }),
        },
        None => issues.push(ValidationIssue {
            key: "spawn-protection".to_string(),
            severity: Severity::Warning,
            message: "spawn-protection is not set".to_string(),
        }),
    }

    issues
}

/// Validates a Minecraft player-list JSON file (`ops.json`, `whitelist.json`, `banned-players.json`).
///
/// Ensures the root value is a JSON array and rejects entries containing the
/// all-zero placeholder UUID. Returns the number of entries on success.
pub fn validate_player_list_json(content: &str) -> Result<usize, String> {
    let value: serde_json::Value =
        serde_json::from_str(content).map_err(|e| format!("invalid JSON: {e}"))?;

    let entries = value
        .as_array()
        .ok_or_else(|| "player list JSON must be an array".to_string())?;

    for (idx, entry) in entries.iter().enumerate() {
        if let Some(uuid) = entry.get("uuid").and_then(|v| v.as_str()) {
            if uuid.eq_ignore_ascii_case(PLACEHOLDER_UUID) {
                return Err(format!(
                    "entry {idx} uses placeholder UUID {PLACEHOLDER_UUID}"
                ));
            }
        }
    }

    Ok(entries.len())
}

/// Verifies the integrity of a `.tar.gz` archive by decompressing and reading all entries.
///
/// Returns the total number of archive entries on success.
pub fn verify_tar_gz(path: &Path) -> Result<usize, String> {
    let file = File::open(path).map_err(|e| format!("failed to open {}: {e}", path.display()))?;
    let gz = GzDecoder::new(file);
    let mut archive = Archive::new(gz);

    let entries = archive
        .entries()
        .map_err(|e| format!("failed to read tar entries: {e}"))?;

    let mut count = 0usize;
    let mut sink = io::sink();
    for entry_res in entries {
        let mut entry = entry_res.map_err(|e| format!("corrupt tar entry: {e}"))?;
        io::copy(&mut entry, &mut sink)
            .map_err(|e| format!("corrupt entry payload or gzip stream: {e}"))?;
        count += 1;
    }

    Ok(count)
}

/// Verifies a file's cryptographic digest against an expected hexadecimal string.
pub fn verify_checksum(path: &Path, algo: ChecksumAlgo, expected_hex: &str) -> Result<(), String> {
    let mut file =
        File::open(path).map_err(|e| format!("failed to open {}: {e}", path.display()))?;

    let actual_hex = match algo {
        ChecksumAlgo::Sha1 => {
            let mut hasher = sha1::Sha1::new();
            copy_to_digest(&mut file, &mut hasher)
                .map_err(|e| format!("failed to read {}: {e}", path.display()))?;
            hex::encode(hasher.finalize())
        }
        ChecksumAlgo::Sha256 => {
            let mut hasher = sha2::Sha256::new();
            copy_to_digest(&mut file, &mut hasher)
                .map_err(|e| format!("failed to read {}: {e}", path.display()))?;
            hex::encode(hasher.finalize())
        }
    };

    let expected = expected_hex.trim();
    if actual_hex.eq_ignore_ascii_case(expected) {
        Ok(())
    } else {
        Err(format!(
            "checksum mismatch: expected {expected}, got {actual_hex}"
        ))
    }
}

fn copy_to_digest<R: Read, D: sha1::Digest>(reader: &mut R, digest: &mut D) -> io::Result<()> {
    let mut buf = [0u8; 8192];
    loop {
        let n = reader.read(&mut buf)?;
        if n == 0 {
            break;
        }
        digest.update(&buf[..n]);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use flate2::write::GzEncoder;
    use flate2::Compression;
    use std::io::Write;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn temp_path(name: &str) -> std::path::PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("clock")
            .as_nanos();
        std::env::temp_dir().join(format!("mc_gitops_rs_{name}_{nanos}"))
    }

    #[test]
    fn parse_server_properties_handles_crlf_and_comments() {
        let raw = "# Minecraft config\r\n\r\n  # Indented comment\r\nmotd=Hello World\r\nonline-mode = true \r\nmax-players=20\n";
        let props = parse_server_properties(raw);

        assert_eq!(props.len(), 3);
        assert_eq!(props.get("motd").map(String::as_str), Some("Hello World"));
        assert_eq!(props.get("online-mode").map(String::as_str), Some("true"));
        assert_eq!(props.get("max-players").map(String::as_str), Some("20"));
    }

    #[test]
    fn validate_server_properties_clean_config_has_no_issues() {
        let raw = "online-mode=true\nenable-rcon=false\nwhite-list=true\nenforce-whitelist=true\nmax-players=20\nspawn-protection=16\n";
        let props = parse_server_properties(raw);
        let issues = validate_server_properties(&props);
        assert!(issues.is_empty(), "expected no issues, got {issues:?}");
    }

    #[test]
    fn validate_server_properties_flags_security_warnings() {
        let raw = "online-mode=false\nenable-rcon=true\nrcon.password=secret\nwhite-list=false\nmax-players=0\nspawn-protection=0\n";
        let props = parse_server_properties(raw);
        let issues = validate_server_properties(&props);

        assert!(issues
            .iter()
            .any(|i| i.key == "online-mode" && i.severity == Severity::Error));
        assert!(issues
            .iter()
            .any(|i| i.key == "enable-rcon" && i.severity == Severity::Warning));
        assert!(issues
            .iter()
            .any(|i| i.key == "white-list" && i.severity == Severity::Warning));
        assert!(issues
            .iter()
            .any(|i| i.key == "max-players" && i.severity == Severity::Error));
        assert!(issues
            .iter()
            .any(|i| i.key == "spawn-protection" && i.severity == Severity::Warning));
    }

    #[test]
    fn validate_server_properties_rcon_requires_password() {
        let raw = "online-mode=TRUE\nenable-rcon=true\nwhite-list=true\nenforce-whitelist=true\nmax-players=20\nspawn-protection=16\n";
        let props = parse_server_properties(raw);
        let issues = validate_server_properties(&props);
        assert!(!issues.iter().any(|i| i.key == "online-mode"));
        assert!(issues
            .iter()
            .any(|i| i.key == "rcon.password" && i.severity == Severity::Error));
    }

    #[test]
    fn validate_player_list_json_accepts_valid_and_rejects_invalid() {
        let valid = r#"[{"uuid":"11111111-2222-3333-4444-555555555555","name":"Steve"}]"#;
        assert_eq!(validate_player_list_json(valid), Ok(1));

        let empty = "[]";
        assert_eq!(validate_player_list_json(empty), Ok(0));

        let non_array = r#"{"uuid":"11111111-2222-3333-4444-555555555555"}"#;
        assert!(validate_player_list_json(non_array).is_err());

        let placeholder =
            r#"[{"uuid":"00000000-0000-0000-0000-000000000000","name":"SamplePlayer"}]"#;
        assert!(validate_player_list_json(placeholder).is_err());
    }

    #[test]
    fn verify_tar_gz_valid_and_corrupt() {
        let valid_path = temp_path("valid.tar.gz");
        {
            let file = File::create(&valid_path).expect("create valid tar.gz");
            let gz = GzEncoder::new(file, Compression::default());
            let mut builder = tar::Builder::new(gz);

            let data = b"server-port=25565\n";
            let mut header = tar::Header::new_gnu();
            header.set_size(data.len() as u64);
            header.set_mode(0o644);
            header.set_cksum();
            builder
                .append_data(&mut header, "server.properties", &data[..])
                .expect("append entry");
            builder.finish().expect("finish tar");
        }

        assert_eq!(verify_tar_gz(&valid_path), Ok(1));
        let _ = std::fs::remove_file(&valid_path);

        let corrupt_path = temp_path("corrupt.tar.gz");
        {
            let mut file = File::create(&corrupt_path).expect("create corrupt tar.gz");
            file.write_all(b"not a valid gzip archive").expect("write");
        }

        assert!(verify_tar_gz(&corrupt_path).is_err());
        let _ = std::fs::remove_file(&corrupt_path);
    }

    #[test]
    fn verify_checksum_sha1_and_sha256() {
        let path = temp_path("checksum.bin");
        std::fs::write(&path, b"minecraft-gitops").expect("write test file");

        // SHA-1("minecraft-gitops") = 493f2e3a42a0d542d41e352305173be56d49c698
        // Let's compute expected via the crates directly or known values:
        let expected_sha1 = {
            let mut h = sha1::Sha1::new();
            h.update(b"minecraft-gitops");
            hex::encode(h.finalize())
        };
        let expected_sha256 = {
            let mut h = sha2::Sha256::new();
            h.update(b"minecraft-gitops");
            hex::encode(h.finalize())
        };

        assert!(verify_checksum(&path, ChecksumAlgo::Sha1, &expected_sha1).is_ok());
        assert!(verify_checksum(&path, ChecksumAlgo::Sha1, &expected_sha1.to_uppercase()).is_ok());
        assert!(verify_checksum(&path, ChecksumAlgo::Sha256, &expected_sha256).is_ok());
        assert!(verify_checksum(&path, ChecksumAlgo::Sha256, "deadbeef").is_err());

        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn validate_server_properties_whitelist_case_insensitive() {
        let raw = "online-mode=TRUE\nenable-rcon=false\nwhite-list=TRUE\nenforce-whitelist=TRUE\nmax-players=20\nspawn-protection=16\n";
        let props = parse_server_properties(raw);
        let issues = validate_server_properties(&props);
        assert!(issues.is_empty(), "expected no issues, got {issues:?}");
    }
}
