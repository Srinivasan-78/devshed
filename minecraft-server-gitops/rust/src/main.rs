use std::fs;
use std::path::PathBuf;
use std::process;

use clap::{Parser, Subcommand};

use mc_gitops_rs::{
    parse_server_properties, validate_player_list_json, validate_server_properties,
    verify_checksum, verify_tar_gz, ChecksumAlgo, Severity,
};

#[derive(Parser)]
#[command(name = "mc-gitops-rs", version, about = "Minecraft server GitOps CLI")]
struct Cli {
    #[command(subcommand)]
    command: Commands,
}

#[derive(Subcommand)]
enum Commands {
    /// Validate a server.properties file for security and operational issues.
    ValidateProps {
        /// Path to server.properties
        path: PathBuf,
        /// Treat warnings as errors
        #[arg(long)]
        strict: bool,
    },
    /// Validate a player-list JSON file (ops.json, whitelist.json, banned-players.json).
    ValidateJson {
        /// Path to the JSON file
        path: PathBuf,
    },
    /// Verify the integrity of a .tar.gz backup archive.
    VerifyBackup {
        /// Path to the .tar.gz archive
        path: PathBuf,
    },
    /// Verify a file's SHA-1 or SHA-256 checksum.
    VerifyChecksum {
        /// Path to the file
        path: PathBuf,
        /// Hash algorithm
        #[arg(long, value_enum)]
        algo: ChecksumAlgo,
        /// Expected hexadecimal digest
        #[arg(long)]
        expected: String,
    },
}

fn main() {
    let cli = Cli::parse();

    let exit_code = match cli.command {
        Commands::ValidateProps { path, strict } => {
            let content = match fs::read_to_string(&path) {
                Ok(c) => c,
                Err(e) => {
                    eprintln!("error: failed to read {}: {e}", path.display());
                    process::exit(1);
                }
            };
            let props = parse_server_properties(&content);
            let issues = validate_server_properties(&props);
            let mut has_failure = false;
            for issue in &issues {
                let label = match issue.severity {
                    Severity::Error => {
                        has_failure = true;
                        "ERROR"
                    }
                    Severity::Warning => {
                        if strict {
                            has_failure = true;
                        }
                        "WARN"
                    }
                };
                eprintln!("[{label}] {}: {}", issue.key, issue.message);
            }
            if has_failure {
                1
            } else {
                println!(
                    "OK: {} ({} properties, {} issues)",
                    path.display(),
                    props.len(),
                    issues.len()
                );
                0
            }
        }
        Commands::ValidateJson { path } => {
            let content = match fs::read_to_string(&path) {
                Ok(c) => c,
                Err(e) => {
                    eprintln!("error: failed to read {}: {e}", path.display());
                    process::exit(1);
                }
            };
            match validate_player_list_json(&content) {
                Ok(count) => {
                    println!("OK: {} ({count} entries)", path.display());
                    0
                }
                Err(e) => {
                    eprintln!("error: {}: {e}", path.display());
                    1
                }
            }
        }
        Commands::VerifyBackup { path } => match verify_tar_gz(&path) {
            Ok(count) => {
                println!("OK: {} ({count} entries verified)", path.display());
                0
            }
            Err(e) => {
                eprintln!("error: {}: {e}", path.display());
                1
            }
        },
        Commands::VerifyChecksum {
            path,
            algo,
            expected,
        } => match verify_checksum(&path, algo, &expected) {
            Ok(()) => {
                println!("OK: {} checksum matches", path.display());
                0
            }
            Err(e) => {
                eprintln!("error: {}: {e}", path.display());
                1
            }
        },
    };

    process::exit(exit_code);
}
