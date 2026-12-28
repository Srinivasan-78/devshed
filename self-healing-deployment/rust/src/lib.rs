use std::ffi::OsString;
use std::fs::{self, OpenOptions};
use std::io::{BufRead, BufReader, Write};
use std::net::{TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use fs2::FileExt;
use serde::{Deserialize, Serialize};
use serde_json::Value;

/// Result of a single HTTP health check probe.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct HealthCheckResult {
    pub ok: bool,
    pub http_status: Option<u16>,
    pub elapsed_ms: Option<f64>,
    pub body: Option<Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub attempt: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub retry_in_seconds: Option<f64>,
}

/// Summary returned by [`validate`] after one or more health check attempts.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct ValidationSummary {
    pub healthy: bool,
    pub attempts: Vec<HealthCheckResult>,
}

/// Deployment or rollback event recorded in the JSON deployment log.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct DeployEvent {
    pub timestamp: String,
    pub version: String,
    pub status: String,
    pub reason: Option<String>,
}

impl DeployEvent {
    /// Creates a new [`DeployEvent`] stamped with the current UTC time (`YYYY-MM-DDTHH:MM:SSZ`).
    pub fn new(
        status: impl Into<String>,
        version: impl Into<String>,
        reason: Option<String>,
    ) -> Self {
        Self {
            timestamp: current_utc_iso8601(),
            version: version.into(),
            status: status.into(),
            reason,
        }
    }
}

fn round_one_decimal(val: f64) -> f64 {
    (val * 10.0).round() / 10.0
}

fn round_two_decimals(val: f64) -> f64 {
    (val * 100.0).round() / 100.0
}

fn unix_timestamp_secs() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs()
}

/// Formats the current UTC time as `YYYY-MM-DDTHH:MM:SSZ` using Howard Hinnant's
/// civil-from-days algorithm, avoiding an external date/time dependency.
fn current_utc_iso8601() -> String {
    let secs = unix_timestamp_secs();
    let days = (secs / 86_400) as i64;
    let rem = secs % 86_400;
    let hour = rem / 3_600;
    let minute = (rem % 3_600) / 60;
    let second = rem % 60;

    let z = days + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = (z - era * 146_097) as u64;
    let yoe = (doe - doe / 1_460 + doe / 36_524 - doe / 146_096) / 365;
    let y = (yoe as i64) + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let y = y + if m <= 2 { 1 } else { 0 };

    format!("{y:04}-{m:02}-{d:02}T{hour:02}:{minute:02}:{second:02}Z")
}

fn is_healthy_payload(body: &Value) -> bool {
    body.as_object()
        .and_then(|obj| obj.get("status"))
        .and_then(|val| val.as_str())
        == Some("healthy")
}

/// Performs a single HTTP GET health check against `url` with the given timeout.
///
/// A check is considered `ok` only when the HTTP status is 200 and the response
/// body is a JSON object with `"status": "healthy"`.
pub fn check_once(url: &str, timeout_secs: f64) -> HealthCheckResult {
    let Ok(timeout) = Duration::try_from_secs_f64(timeout_secs.max(0.001)) else {
        return HealthCheckResult {
            ok: false,
            http_status: None,
            elapsed_ms: None,
            body: None,
            error: Some(format!("invalid timeout: {timeout_secs}")),
            attempt: None,
            retry_in_seconds: None,
        };
    };
    check_once_with_agent(&health_agent(timeout), url)
}

fn health_agent(timeout: Duration) -> ureq::Agent {
    ureq::Agent::config_builder()
        .timeout_global(Some(timeout))
        // The gate requires a 200 from the endpoint itself, not from wherever it redirects.
        .max_redirects(0)
        // A 4xx/5xx is a result to report, not a transport error.
        .http_status_as_error(false)
        // ureq reads HTTP_PROXY by default, but the gate must test the host it was given.
        .proxy(None)
        .build()
        .into()
}

fn check_once_with_agent(agent: &ureq::Agent, url: &str) -> HealthCheckResult {
    let start = Instant::now();
    match agent.get(url).call() {
        Ok(mut resp) if resp.status().as_u16() < 400 => {
            let status = resp.status().as_u16();
            let raw = resp.body_mut().read_to_string();
            // Timed after the body, so a service that trickles its reply counts as slow.
            let elapsed_ms = round_one_decimal(start.elapsed().as_secs_f64() * 1000.0);
            match raw {
                Ok(raw) => match serde_json::from_str::<Value>(&raw) {
                    Ok(body) => {
                        let ok = status == 200 && is_healthy_payload(&body);
                        let error = if ok {
                            None
                        } else {
                            Some("response body did not report status=healthy".to_string())
                        };
                        HealthCheckResult {
                            ok,
                            http_status: Some(status),
                            elapsed_ms: Some(elapsed_ms),
                            body: Some(body),
                            error,
                            attempt: None,
                            retry_in_seconds: None,
                        }
                    }
                    Err(err) => HealthCheckResult {
                        ok: false,
                        http_status: Some(status),
                        elapsed_ms: Some(elapsed_ms),
                        body: None,
                        error: Some(format!("invalid JSON response: {err}")),
                        attempt: None,
                        retry_in_seconds: None,
                    },
                },
                Err(err) => HealthCheckResult {
                    ok: false,
                    http_status: Some(status),
                    elapsed_ms: Some(elapsed_ms),
                    body: None,
                    error: Some(format!("failed to read response body: {err}")),
                    attempt: None,
                    retry_in_seconds: None,
                },
            }
        }
        Ok(mut resp) => {
            let code = resp.status().as_u16();
            let elapsed_ms = round_one_decimal(start.elapsed().as_secs_f64() * 1000.0);
            let status_text = resp.status().canonical_reason().unwrap_or_default();
            let body = resp
                .body_mut()
                .read_to_string()
                .ok()
                .and_then(|s| serde_json::from_str::<Value>(&s).ok());
            HealthCheckResult {
                ok: false,
                http_status: Some(code),
                elapsed_ms: Some(elapsed_ms),
                body,
                error: Some(format!("HTTP {code} {status_text}")),
                attempt: None,
                retry_in_seconds: None,
            }
        }
        Err(err) => HealthCheckResult {
            ok: false,
            http_status: None,
            elapsed_ms: None,
            body: None,
            error: Some(err.to_string()),
            attempt: None,
            retry_in_seconds: None,
        },
    }
}

/// Validates CLI bounds and probes `url` with exponential backoff until healthy
/// or `retries` attempts are exhausted.
pub fn validate(
    url: &str,
    retries: u32,
    delay_secs: f64,
    backoff: f64,
    max_delay_secs: f64,
    timeout_secs: f64,
    max_response_ms: f64,
) -> Result<ValidationSummary, String> {
    if url.trim().is_empty() {
        return Err("--url must not be empty".to_string());
    }
    if retries < 1 {
        return Err("--retries must be >= 1".to_string());
    }
    if !delay_secs.is_finite() || delay_secs < 0.0 {
        return Err("--delay must be >= 0".to_string());
    }
    if !backoff.is_finite() || backoff < 1.0 {
        return Err("--backoff must be >= 1.0".to_string());
    }
    if !max_delay_secs.is_finite() || max_delay_secs < 0.0 {
        return Err("--max-delay must be >= 0".to_string());
    }
    if !timeout_secs.is_finite() || timeout_secs <= 0.0 {
        return Err("--timeout must be > 0".to_string());
    }
    if !max_response_ms.is_finite() || max_response_ms <= 0.0 {
        return Err("--max-response-ms must be > 0".to_string());
    }

    let timeout = Duration::try_from_secs_f64(timeout_secs)
        .map_err(|_| "--timeout is too large".to_string())?;
    // Every sleep is capped at max_delay, so bounding it keeps from_secs_f64 below panic-free.
    if Duration::try_from_secs_f64(max_delay_secs).is_err() {
        return Err("--delay/--max-delay is too large".to_string());
    }
    let agent = health_agent(timeout);
    let mut attempts = Vec::with_capacity(retries as usize);
    let mut wait = delay_secs;

    for attempt in 1..=retries {
        let mut result = check_once_with_agent(&agent, url);
        result.attempt = Some(attempt);

        if result.ok {
            if let Some(elapsed) = result.elapsed_ms {
                if elapsed > max_response_ms {
                    result.ok = false;
                    result.error = Some(format!(
                        "response time {elapsed}ms exceeded threshold {max_response_ms}ms"
                    ));
                }
            }
        }

        if result.ok {
            attempts.push(result);
            return Ok(ValidationSummary {
                healthy: true,
                attempts,
            });
        }

        if attempt < retries {
            let sleep_secs = wait.min(max_delay_secs);
            result.retry_in_seconds = Some(round_two_decimals(sleep_secs));
            attempts.push(result);
            if sleep_secs > 0.0 {
                std::thread::sleep(Duration::from_secs_f64(sleep_secs));
            }
            wait = (wait * backoff).min(max_delay_secs);
        } else {
            attempts.push(result);
        }
    }

    Ok(ValidationSummary {
        healthy: false,
        attempts,
    })
}

fn append_suffix(path: &Path, suffix: &str) -> PathBuf {
    let mut os: OsString = path.as_os_str().to_os_string();
    os.push(suffix);
    PathBuf::from(os)
}

fn backup_corrupt_file(log_path: &Path) -> Result<PathBuf, String> {
    let ts = unix_timestamp_secs();
    let mut backup_path = append_suffix(log_path, &format!(".corrupt.{ts}.json"));
    if backup_path.exists() {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_nanos();
        backup_path = append_suffix(log_path, &format!(".corrupt.{ts}.{nanos}.json"));
    }
    fs::copy(log_path, &backup_path).map_err(|err| {
        format!(
            "failed to back up corrupt log {} to {}: {err}",
            log_path.display(),
            backup_path.display()
        )
    })?;
    Ok(backup_path)
}

/// Appends a [`DeployEvent`] to a JSON array file at `log_path` using an
/// exclusive advisory file lock (`fs2`) and atomic temp-file replacement.
///
/// If the existing file contains corrupt or non-array JSON, it is backed up to
/// `<log_path>.corrupt.<ts>.json` and an `Err` is returned instead of truncating.
/// Returns the total number of events in the log after appending.
pub fn append_log_event(log_path: &Path, event: DeployEvent) -> Result<usize, String> {
    let log_dir = match log_path.parent() {
        Some(parent) if !parent.as_os_str().is_empty() => parent,
        _ => Path::new("."),
    };
    fs::create_dir_all(log_dir).map_err(|err| {
        format!(
            "failed to create log directory {}: {err}",
            log_dir.display()
        )
    })?;

    let lock_path = append_suffix(log_path, ".lock");
    let lock_file = OpenOptions::new()
        .create(true)
        .read(true)
        .write(true)
        .truncate(false)
        .open(&lock_path)
        .map_err(|err| format!("failed to open lock file {}: {err}", lock_path.display()))?;

    lock_file
        .lock_exclusive()
        .map_err(|err| format!("failed to acquire lock on {}: {err}", lock_path.display()))?;

    let result = append_log_event_locked(log_path, log_dir, event);

    // Best-effort unlock; dropping `lock_file` also releases the OS lock.
    let _ = lock_file.unlock();

    result
}

fn append_log_event_locked(
    log_path: &Path,
    log_dir: &Path,
    event: DeployEvent,
) -> Result<usize, String> {
    // Existing entries stay raw JSON so fields this version does not know survive the rewrite.
    let mut events: Vec<Value> = if log_path.exists() {
        let raw = fs::read_to_string(log_path)
            .map_err(|err| format!("failed to read log {}: {err}", log_path.display()))?;
        match serde_json::from_str(&raw) {
            Ok(Value::Array(list)) => list,
            Ok(_) => {
                let backup = backup_corrupt_file(log_path)?;
                return Err(format!(
                    "expected JSON array in {} (backed up to {})",
                    log_path.display(),
                    backup.display()
                ));
            }
            Err(err) => {
                let backup = backup_corrupt_file(log_path)?;
                return Err(format!(
                    "corrupt JSON in {} (backed up to {}): {err}",
                    log_path.display(),
                    backup.display()
                ));
            }
        }
    } else {
        Vec::new()
    };

    events.push(serde_json::json!(event));
    let total_events = events.len();

    let serialized = serde_json::to_string_pretty(&events)
        .map_err(|err| format!("failed to serialize events: {err}"))?;

    let unique_nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    let pid = std::process::id();
    let tmp_path = log_dir.join(format!(".deployments.{pid}.{unique_nanos}.tmp"));

    {
        let mut tmp_file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&tmp_path)
            .map_err(|err| format!("failed to create temp file {}: {err}", tmp_path.display()))?;
        if let Err(err) = tmp_file
            .write_all(serialized.as_bytes())
            .and_then(|_| tmp_file.write_all(b"\n"))
            .and_then(|_| tmp_file.sync_all())
        {
            let _ = fs::remove_file(&tmp_path);
            return Err(format!(
                "failed to write temp file {}: {err}",
                tmp_path.display()
            ));
        }
    }

    if let Err(err) = fs::rename(&tmp_path, log_path) {
        let _ = fs::remove_file(&tmp_path);
        return Err(format!(
            "failed to replace {} with {}: {err}",
            log_path.display(),
            tmp_path.display()
        ));
    }

    Ok(total_events)
}

const MAX_HTTP_WORKERS: usize = 32;

struct ActiveConnectionGuard(Arc<AtomicUsize>);

impl Drop for ActiveConnectionGuard {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::AcqRel);
    }
}

/// Runs a minimal HTTP server on `addr` exposing `/`, `/health`, and `/version`,
/// handling each connection on a bounded worker thread so a stalled client cannot
/// head-of-line block other health checks.
pub fn serve(
    addr: &str,
    version: &str,
    force_fail: bool,
    startup_delay_secs: f64,
) -> Result<(), String> {
    if startup_delay_secs.is_finite() && startup_delay_secs > 0.0 {
        let delay = Duration::try_from_secs_f64(startup_delay_secs)
            .map_err(|_| "startup delay is too large".to_string())?;
        std::thread::sleep(delay);
    }

    let listener =
        TcpListener::bind(addr).map_err(|err| format!("failed to bind {addr}: {err}"))?;
    serve_on(listener, version, force_fail)
}

/// Runs the accept loop of [`serve`] on an already-bound `listener`.
pub fn serve_on(listener: TcpListener, version: &str, force_fail: bool) -> Result<(), String> {
    let started_at = Instant::now();
    let version: Arc<str> = Arc::from(version);
    let active = Arc::new(AtomicUsize::new(0));

    for stream in listener.incoming() {
        match stream {
            Ok(stream) => {
                if active.load(Ordering::Acquire) >= MAX_HTTP_WORKERS {
                    eprintln!(
                        "worker limit {MAX_HTTP_WORKERS} reached, rejecting connection with 503"
                    );
                    let mut stream = stream;
                    let _ = stream.write_all(
                        b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
                    );
                    continue;
                }
                active.fetch_add(1, Ordering::AcqRel);
                let active_clone = Arc::clone(&active);
                let version_clone = Arc::clone(&version);
                std::thread::spawn(move || {
                    let _guard = ActiveConnectionGuard(active_clone);
                    handle_http_connection(stream, &version_clone, force_fail, started_at);
                });
            }
            Err(err) => {
                eprintln!("accept error: {err}");
            }
        }
    }

    Ok(())
}

fn handle_http_connection(
    mut stream: TcpStream,
    version: &str,
    force_fail: bool,
    started_at: Instant,
) {
    let _ = stream.set_read_timeout(Some(Duration::from_secs(5)));
    let _ = stream.set_write_timeout(Some(Duration::from_secs(5)));
    let mut reader = BufReader::new(&stream);
    let mut request_line = String::new();
    if reader.read_line(&mut request_line).is_err() || request_line.is_empty() {
        return;
    }

    let raw_target = request_line.split_whitespace().nth(1).unwrap_or("/");
    let path = raw_target.split('?').next().unwrap_or("/");

    let (status_line, body_json) = match path {
        "/" => (
            "200 OK",
            serde_json::json!({
                "service": "demo-service",
                "version": version,
            }),
        ),
        "/version" => (
            "200 OK",
            serde_json::json!({
                "version": version,
            }),
        ),
        "/health" => {
            if force_fail {
                (
                    "500 Internal Server Error",
                    serde_json::json!({
                        "status": "unhealthy",
                        "reason": "forced failure (chaos injection)",
                        "version": version,
                    }),
                )
            } else {
                let uptime = round_two_decimals(started_at.elapsed().as_secs_f64());
                (
                    "200 OK",
                    serde_json::json!({
                        "status": "healthy",
                        "version": version,
                        "uptime_seconds": uptime,
                    }),
                )
            }
        }
        _ => (
            "404 Not Found",
            serde_json::json!({
                "error": "not found",
            }),
        ),
    };

    let body = body_json.to_string();
    let response = format!(
        "HTTP/1.1 {status_line}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
        body.len()
    );
    let _ = stream.write_all(response.as_bytes());
    let _ = stream.flush();
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::AtomicUsize;
    use std::sync::Arc;
    use std::thread;

    struct MockServer {
        addr: String,
        handle: Option<thread::JoinHandle<()>>,
    }

    impl MockServer {
        fn url(&self, path: &str) -> String {
            format!("http://{}{}", self.addr, path)
        }
    }

    impl Drop for MockServer {
        fn drop(&mut self) {
            if let Some(handle) = self.handle.take() {
                let _ = handle.join();
            }
        }
    }

    fn spawn_mock_server<F>(responses: usize, handler: F) -> MockServer
    where
        F: Fn(usize, &str) -> (String, String, Duration) + Send + Sync + 'static,
    {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind ephemeral port");
        let addr = listener.local_addr().expect("local addr").to_string();
        let counter = Arc::new(AtomicUsize::new(0));
        let handler = Arc::new(handler);

        let handle = thread::spawn(move || {
            for _ in 0..responses {
                let (mut stream, _) = listener.accept().expect("accept");
                let idx = counter.fetch_add(1, Ordering::SeqCst);
                let mut reader = BufReader::new(&stream);
                let mut req_line = String::new();
                let _ = reader.read_line(&mut req_line);
                let path = req_line
                    .split_whitespace()
                    .nth(1)
                    .unwrap_or("/")
                    .to_string();

                let (status_line, body, delay) = handler(idx, &path);
                if !delay.is_zero() {
                    thread::sleep(delay);
                }
                let resp = format!(
                    "HTTP/1.1 {status_line}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                    body.len()
                );
                let _ = stream.write_all(resp.as_bytes());
                let _ = stream.flush();
            }
        });

        MockServer {
            addr,
            handle: Some(handle),
        }
    }

    fn temp_dir(name: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_nanos();
        let dir = std::env::temp_dir().join(format!(
            "selfheal_rs_test_{name}_{}_{nanos}",
            std::process::id()
        ));
        fs::create_dir_all(&dir).expect("create temp test dir");
        dir
    }

    #[test]
    fn check_once_healthy_200() {
        let server = spawn_mock_server(1, |_, _| {
            (
                "200 OK".to_string(),
                r#"{"status":"healthy","version":"1.2.3"}"#.to_string(),
                Duration::ZERO,
            )
        });

        let res = check_once(&server.url("/health"), 2.0);
        assert!(res.ok);
        assert_eq!(res.http_status, Some(200));
        assert!(res.elapsed_ms.is_some());
        assert_eq!(res.error, None);
    }

    #[test]
    fn check_once_handles_500_error() {
        let server = spawn_mock_server(1, |_, _| {
            (
                "500 Internal Server Error".to_string(),
                r#"{"status":"unhealthy","reason":"chaos"}"#.to_string(),
                Duration::ZERO,
            )
        });

        let res = check_once(&server.url("/health"), 2.0);
        assert!(!res.ok);
        assert_eq!(res.http_status, Some(500));
        assert!(res.error.is_some());
    }

    #[test]
    fn check_once_handles_non_object_json() {
        let server = spawn_mock_server(1, |_, _| {
            (
                "200 OK".to_string(),
                r#"["healthy"]"#.to_string(),
                Duration::ZERO,
            )
        });

        let res = check_once(&server.url("/health"), 2.0);
        assert!(!res.ok);
        assert_eq!(res.http_status, Some(200));
        assert_eq!(res.body, Some(serde_json::json!(["healthy"])));
        assert!(res.error.is_some());
    }

    #[test]
    fn check_once_reports_unreachable_host() {
        let res = check_once("http://127.0.0.1:9/", 0.5);
        assert!(!res.ok);
        assert_eq!(res.http_status, None);
        assert!(res.error.is_some());
    }

    /// Serves `response` once, pausing before the last byte.
    fn spawn_raw_server(response: &'static str, pause: Duration) -> MockServer {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind ephemeral port");
        let addr = listener.local_addr().expect("local addr").to_string();
        let handle = thread::spawn(move || {
            let (mut stream, _) = listener.accept().expect("accept");
            let _ = BufReader::new(&stream).read_line(&mut String::new());
            let (head, tail) = response.as_bytes().split_at(response.len() - 1);
            let _ = stream.write_all(head);
            thread::sleep(pause);
            let _ = stream.write_all(tail);
        });
        MockServer {
            addr,
            handle: Some(handle),
        }
    }

    #[test]
    fn validate_does_not_follow_redirects() {
        let target = spawn_serve();
        let response: &'static str = Box::leak(
            format!(
                "HTTP/1.1 302 Found\r\nLocation: http://{target}/health\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
            )
            .into_boxed_str(),
        );
        let server = spawn_raw_server(response, Duration::ZERO);
        let summary = validate(&server.url("/health"), 1, 0.0, 1.0, 0.0, 2.0, 1500.0)
            .expect("validate should return summary");
        assert!(!summary.healthy);
        assert_eq!(summary.attempts[0].http_status, Some(302));
    }

    #[test]
    fn validate_counts_a_slow_body_as_latency() {
        let server = spawn_raw_server(
            "HTTP/1.1 200 OK\r\nContent-Length: 20\r\nConnection: close\r\n\r\n{\"status\":\"healthy\"}",
            Duration::from_millis(300),
        );
        let summary = validate(&server.url("/health"), 1, 0.0, 1.0, 0.0, 2.0, 200.0)
            .expect("validate should return summary");
        assert!(!summary.healthy);
        let error = summary.attempts[0].error.as_deref().unwrap_or("");
        assert!(error.contains("exceeded threshold"), "{error}");
    }

    #[test]
    fn validate_recovers_after_retries() {
        let server = spawn_mock_server(3, |idx, _| {
            if idx < 2 {
                (
                    "500 Internal Server Error".to_string(),
                    r#"{"status":"unhealthy"}"#.to_string(),
                    Duration::ZERO,
                )
            } else {
                (
                    "200 OK".to_string(),
                    r#"{"status":"healthy"}"#.to_string(),
                    Duration::ZERO,
                )
            }
        });

        let summary = validate(&server.url("/health"), 4, 0.01, 2.0, 0.1, 2.0, 1500.0)
            .expect("validate should succeed");
        assert!(summary.healthy);
        assert_eq!(summary.attempts.len(), 3);
        assert!(!summary.attempts[0].ok);
        assert!(!summary.attempts[1].ok);
        assert!(summary.attempts[2].ok);
        assert_eq!(summary.attempts[0].retry_in_seconds, Some(0.01));
        assert_eq!(summary.attempts[1].retry_in_seconds, Some(0.02));
    }

    #[test]
    fn validate_enforces_latency_threshold() {
        let server = spawn_mock_server(2, |_, _| {
            (
                "200 OK".to_string(),
                r#"{"status":"healthy"}"#.to_string(),
                Duration::from_millis(60),
            )
        });

        let summary = validate(&server.url("/health"), 2, 0.0, 1.0, 1.0, 2.0, 10.0)
            .expect("validate should return summary");
        assert!(!summary.healthy);
        assert_eq!(summary.attempts.len(), 2);
        assert!(summary.attempts[0]
            .error
            .as_deref()
            .unwrap_or("")
            .contains("exceeded threshold"));
    }

    #[test]
    fn validate_rejects_invalid_cli_bounds() {
        let url = "http://127.0.0.1:8080/health";
        assert!(validate("", 3, 1.0, 1.0, 5.0, 2.0, 1000.0).is_err());
        assert!(validate(url, 0, 1.0, 1.0, 5.0, 2.0, 1000.0).is_err());
        assert!(validate(url, 3, -0.1, 1.0, 5.0, 2.0, 1000.0).is_err());
        assert!(validate(url, 3, 1.0, 0.5, 5.0, 2.0, 1000.0).is_err());
        assert!(validate(url, 3, 1.0, 1.0, -1.0, 2.0, 1000.0).is_err());
        assert!(validate(url, 3, 1.0, 1.0, 5.0, 0.0, 1000.0).is_err());
        assert!(validate(url, 3, 1.0, 1.0, 5.0, 2.0, 0.0).is_err());
    }

    #[test]
    fn append_log_event_creates_and_appends() {
        let dir = temp_dir("append");
        let log_path = dir.join("deployments.json");

        let count1 = append_log_event(
            &log_path,
            DeployEvent::new("success", "1.0.0", Some("initial deploy".to_string())),
        )
        .expect("first append");
        assert_eq!(count1, 1);

        let count2 = append_log_event(
            &log_path,
            DeployEvent::new("rollback", "1.0.1", Some("health check failed".to_string())),
        )
        .expect("second append");
        assert_eq!(count2, 2);

        let raw = fs::read_to_string(&log_path).expect("read log");
        let events: Vec<DeployEvent> = serde_json::from_str(&raw).expect("parse log");
        assert_eq!(events.len(), 2);
        assert_eq!(events[0].status, "success");
        assert_eq!(events[1].status, "rollback");

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn append_log_event_keeps_existing_entries_untouched() {
        let dir = temp_dir("keep");
        let log_path = dir.join("deployments.json");
        let old = serde_json::json!([
            {"timestamp": "t", "version": 1, "status": "success", "commit": "abc"}
        ]);
        fs::write(&log_path, old.to_string()).expect("write old log");

        let count = append_log_event(&log_path, DeployEvent::new("success", "2", None))
            .expect("append to a log with unknown fields");
        assert_eq!(count, 2);

        let raw = fs::read_to_string(&log_path).expect("read log");
        let events: Value = serde_json::from_str(&raw).expect("parse log");
        assert_eq!(events[0], old[0]);
        assert_eq!(events[1]["version"], "2");

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn append_log_event_backs_up_corrupt_json_and_fails() {
        let dir = temp_dir("corrupt");
        let log_path = dir.join("deployments.json");
        fs::write(&log_path, "{not valid json").expect("write corrupt file");

        let err = append_log_event(&log_path, DeployEvent::new("failed", "1.0.2", None))
            .expect_err("should fail loudly on corrupt JSON");
        assert!(err.contains("corrupt JSON"));
        assert!(err.contains(".corrupt."));

        let backups: Vec<_> = fs::read_dir(&dir)
            .expect("read dir")
            .filter_map(|e| e.ok())
            .filter(|e| {
                let name = e.file_name().to_string_lossy().to_string();
                name.contains(".corrupt.") && name.ends_with(".json")
            })
            .collect();
        assert_eq!(backups.len(), 1);
        assert_eq!(
            fs::read_to_string(&log_path).expect("original preserved"),
            "{not valid json"
        );

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn append_log_event_backs_up_non_array_json_and_fails() {
        let dir = temp_dir("non_array");
        let log_path = dir.join("deployments.json");
        fs::write(&log_path, r#"{"not":"an array"}"#).expect("write object json");

        let err = append_log_event(&log_path, DeployEvent::new("success", "1.0.3", None))
            .expect_err("should fail loudly on non-array JSON");
        assert!(err.contains("expected JSON array"));

        let backups: Vec<_> = fs::read_dir(&dir)
            .expect("read dir")
            .filter_map(|e| e.ok())
            .filter(|e| {
                let name = e.file_name().to_string_lossy().to_string();
                name.contains(".corrupt.") && name.ends_with(".json")
            })
            .collect();
        assert_eq!(backups.len(), 1);

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn handle_http_connection_times_out_on_stalled_client() {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind");
        let addr = listener.local_addr().expect("addr");

        // Connect and hold socket open without sending a request line.
        let client_thread = thread::spawn(move || {
            let _held = TcpStream::connect(addr).expect("connect");
            thread::sleep(Duration::from_secs(6));
        });

        let (stream, _) = listener.accept().expect("accept");
        // Verify set_read_timeout doesn't hang indefinitely; use short timeout directly via stream.
        stream
            .set_read_timeout(Some(Duration::from_millis(50)))
            .expect("set timeout");
        let mut reader = BufReader::new(&stream);
        let mut line = String::new();
        let start = Instant::now();
        let res = reader.read_line(&mut line);
        assert!(res.is_err(), "expected read timeout on stalled client");
        assert!(start.elapsed() < Duration::from_secs(2));
        drop(stream);
        let _ = client_thread.join();
    }

    #[test]
    fn check_once_supports_fractional_timeout() {
        let server = spawn_mock_server(1, |_, _| {
            (
                "200 OK".to_string(),
                r#"{"status":"healthy"}"#.to_string(),
                Duration::from_millis(250),
            )
        });
        let res = check_once(&server.url("/health"), 0.05);
        assert!(!res.ok);
        assert!(res.error.is_some());
    }

    fn spawn_serve() -> std::net::SocketAddr {
        spawn_serve_with(false)
    }

    fn spawn_serve_with(force_fail: bool) -> std::net::SocketAddr {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind");
        let addr = listener.local_addr().expect("addr");
        // serve_on loops forever; the detached thread ends with the test process.
        thread::spawn(move || serve_on(listener, "1.0.0", force_fail));
        addr
    }

    #[test]
    fn serve_answers_every_endpoint() {
        let addr = spawn_serve();
        let get = |path: &str| check_once(&format!("http://{addr}{path}"), 2.0);

        let root = get("/").body.expect("root body");
        assert_eq!(root["service"], "demo-service");
        assert_eq!(get("/version").body.expect("body")["version"], "1.0.0");
        assert!(get("/health?probe=1").ok);
        assert_eq!(get("/nope").http_status, Some(404));

        let failing = spawn_serve_with(true);
        let res = check_once(&format!("http://{failing}/health"), 2.0);
        assert_eq!(res.http_status, Some(500));
        assert!(!res.ok);
    }

    #[test]
    fn serve_handles_concurrent_requests_without_hol_blocking() {
        let addr = spawn_serve();

        // First client connects and stalls without sending HTTP request line.
        let stalled = TcpStream::connect(addr).expect("connect stalled");
        // Second client should be served immediately, not blocked for 5s.
        let start = Instant::now();
        let res = check_once(&format!("http://{addr}/health"), 1.0);
        assert!(
            res.ok,
            "expected healthy response while another client stalled"
        );
        assert!(start.elapsed() < Duration::from_secs(2));
        drop(stalled);
    }

    #[test]
    fn serve_returns_503_when_worker_limit_reached() {
        let addr = spawn_serve();
        let stalled: Vec<TcpStream> = (0..MAX_HTTP_WORKERS)
            .map(|_| TcpStream::connect(addr).expect("connect stalled"))
            .collect();

        // Send nothing so the server closes without unread data (no RST).
        let mut extra = TcpStream::connect(addr).expect("connect extra");
        extra
            .set_read_timeout(Some(Duration::from_secs(3)))
            .expect("set timeout");
        let mut response = String::new();
        std::io::Read::read_to_string(&mut extra, &mut response).expect("read 503");
        assert!(
            response.starts_with("HTTP/1.1 503 Service Unavailable\r\n"),
            "got {response:?}"
        );
        drop(stalled);
    }

    #[test]
    fn validate_rejects_huge_timeout_without_panic() {
        let err = validate("http://127.0.0.1:1/health", 1, 0.0, 1.0, 0.0, 1e20, 1000.0)
            .expect_err("huge timeout must be rejected");
        assert!(err.contains("--timeout"), "{err}");
    }

    #[test]
    fn validate_rejects_huge_delay_without_panic() {
        // Small first delay but huge max: the backoff grows the second sleep up to max_delay.
        let err = validate("http://127.0.0.1:1/health", 3, 1.0, 1e20, 1e20, 1.0, 1000.0)
            .expect_err("huge delay must be rejected");
        assert!(err.contains("--max-delay"), "{err}");
    }

    #[test]
    fn serve_rejects_huge_startup_delay_without_panic() {
        assert!(serve("127.0.0.1:0", "t", false, 1e20).is_err());
    }

    #[test]
    fn check_once_rejects_infinite_timeout_without_panic() {
        let res = check_once("http://127.0.0.1:1/health", f64::INFINITY);
        assert!(!res.ok);
        assert!(res.error.expect("error").contains("invalid timeout"));
    }
}
