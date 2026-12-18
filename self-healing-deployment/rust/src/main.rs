use std::path::PathBuf;
use std::process;

use clap::{Parser, Subcommand, ValueEnum};
use selfheal_rs::{append_log_event, serve, validate, DeployEvent};

#[derive(Parser)]
#[command(
    name = "selfheal-rs",
    version,
    about = "Self-healing deployment health gate, atomic event logger, and demo HTTP service"
)]
struct Cli {
    #[command(subcommand)]
    command: Commands,
}

#[derive(Subcommand)]
enum Commands {
    /// Probe a deployment /health endpoint with exponential backoff and latency bounds.
    Validate {
        /// Target health check URL (e.g. http://127.0.0.1:8080/health).
        #[arg(long)]
        url: String,
        /// Maximum number of probe attempts (>= 1).
        #[arg(long, default_value_t = 5)]
        retries: u32,
        /// Initial delay in seconds between failed attempts (>= 0).
        #[arg(long, default_value_t = 2.0)]
        delay: f64,
        /// Exponential backoff multiplier applied after each failed attempt (>= 1.0).
        #[arg(long, default_value_t = 1.0)]
        backoff: f64,
        /// Maximum delay cap in seconds (>= 0).
        #[arg(long, default_value_t = 10.0)]
        max_delay: f64,
        /// Per-request timeout in seconds (> 0).
        #[arg(long, default_value_t = 3.0)]
        timeout: f64,
        /// Maximum acceptable response time in milliseconds (> 0).
        #[arg(long, default_value_t = 1500.0)]
        max_response_ms: f64,
    },
    /// Atomically append a deployment event to a JSON array log file.
    LogEvent {
        /// Event status.
        #[arg(long, value_enum)]
        status: EventStatus,
        /// Deployed or rolled-back application version.
        #[arg(long)]
        version: String,
        /// Path to the JSON deployment log file.
        #[arg(long)]
        log_path: PathBuf,
        /// Optional human-readable reason for the event.
        #[arg(long)]
        reason: Option<String>,
    },
    /// Start a lightweight synchronous HTTP server exposing /, /health, and /version.
    Serve {
        /// Socket address to bind (e.g. 0.0.0.0:8080).
        #[arg(long, default_value = "0.0.0.0:8080")]
        addr: String,
        /// Application version reported by / and /health.
        #[arg(long, env = "APP_VERSION", default_value = "unknown")]
        version: String,
        /// Force /health to return HTTP 500 for chaos testing.
        #[arg(long, env = "FORCE_FAIL", default_value_t = false)]
        force_fail: bool,
        /// Simulated startup delay in seconds before binding the listener.
        #[arg(long, env = "STARTUP_DELAY", default_value_t = 0.0)]
        startup_delay: f64,
    },
}

#[derive(Clone, Copy, ValueEnum)]
enum EventStatus {
    Success,
    Rollback,
    Failed,
}

impl EventStatus {
    fn as_str(self) -> &'static str {
        match self {
            Self::Success => "success",
            Self::Rollback => "rollback",
            Self::Failed => "failed",
        }
    }
}

fn main() {
    let cli = Cli::parse();

    match cli.command {
        Commands::Validate {
            url,
            retries,
            delay,
            backoff,
            max_delay,
            timeout,
            max_response_ms,
        } => match validate(
            &url,
            retries,
            delay,
            backoff,
            max_delay,
            timeout,
            max_response_ms,
        ) {
            Ok(summary) => {
                match serde_json::to_string_pretty(&summary) {
                    Ok(json) => println!("{json}"),
                    Err(err) => {
                        eprintln!("Error serializing summary: {err}");
                        process::exit(1);
                    }
                }
                if !summary.healthy {
                    process::exit(1);
                }
            }
            Err(err) => {
                eprintln!("Error: {err}");
                process::exit(1);
            }
        },
        Commands::LogEvent {
            status,
            version,
            log_path,
            reason,
        } => {
            let event = DeployEvent::new(status.as_str(), version, reason);
            match append_log_event(&log_path, event) {
                Ok(total) => {
                    println!(
                        "{{\"ok\":true,\"total_events\":{total},\"log_path\":{}}}",
                        serde_json::to_string(&log_path.display().to_string())
                            .unwrap_or_else(|_| "\"\"".to_string())
                    );
                }
                Err(err) => {
                    eprintln!("Error: {err}");
                    process::exit(1);
                }
            }
        }
        Commands::Serve {
            addr,
            version,
            force_fail,
            startup_delay,
        } => {
            if let Err(err) = serve(&addr, &version, force_fail, startup_delay) {
                eprintln!("Error: {err}");
                process::exit(1);
            }
        }
    }
}
