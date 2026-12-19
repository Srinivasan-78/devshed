//! Static analyzer and auto-optimizer for GitHub Actions CI cost waste.

use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet};
use std::fmt;
use std::fs;
use std::path::{Path, PathBuf};
use yaml_rust2::yaml::Hash;
use yaml_rust2::{Yaml, YamlEmitter, YamlLoader};

/// Standard GitHub-hosted runner per-minute USD rates.
pub const UBUNTU_RATE_USD: f64 = 0.008;
pub const WINDOWS_RATE_USD: f64 = 0.016;
pub const MACOS_RATE_USD: f64 = 0.080;

const DEFAULT_RUNS_PER_MONTH: f64 = 120.0;
const DEFAULT_AVG_JOB_MINUTES: f64 = 6.0;
const DEFAULT_TIMEOUT_MINUTES: i64 = 20;
const CO2_GRAMS_PER_RUNNER_MIN: f64 = 0.4;

const MACOS_SIGNALS: &[&str] = &[
    "xcode",
    "xcodebuild",
    "xcrun",
    "pod ",
    "cocoapods",
    "brew ",
    "codesign",
    "notarytool",
    "macos",
    "darwin",
    ".dmg",
    ".app",
];

const WINDOWS_SIGNALS: &[&str] = &[
    "powershell",
    "pwsh",
    ".ps1",
    "choco ",
    "choco.exe",
    "ghaction-chocolatey",
    "winget",
    "msbuild",
    "msvc",
    "vswhere",
    "wix",
    "candle.exe",
    "light.exe",
    ".msi",
    "windows",
];

const NON_MATRIX_JOB_KEYWORDS: &[&str] = &[
    "lint",
    "typecheck",
    "type-check",
    "mypy",
    "pyright",
    "ruff",
    "eslint",
    "flake8",
    "pylint",
    "prettier",
    "black",
    "docs",
    "mkdocs",
    "sphinx",
    "typedoc",
    "javadoc",
];

/// Severity level for a cost-optimization finding.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Severity {
    High,
    Medium,
    Low,
}

impl fmt::Display for Severity {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Severity::High => write!(f, "HIGH"),
            Severity::Medium => write!(f, "MEDIUM"),
            Severity::Low => write!(f, "LOW"),
        }
    }
}

/// Identifier for each static analysis rule.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize)]
#[serde(rename_all = "kebab-case")]
pub enum RuleId {
    MissingDependencyCache,
    MissingDockerCache,
    UnfilteredTriggers,
    MissingConcurrency,
    ExpensiveRunnerOs,
    MissingTimeout,
    RedundantMatrix,
    UnpinnedAction,
}

/// Ordered list of savings breakdown categories.
pub const SAVINGS_CATEGORIES: &[&str] = &[
    "caching",
    "triggers",
    "concurrency",
    "runner_os",
    "matrix",
    "timeout",
    "security",
];

impl RuleId {
    /// Return the savings breakdown category for this rule.
    pub fn category(self) -> &'static str {
        match self {
            RuleId::MissingDependencyCache | RuleId::MissingDockerCache => "caching",
            RuleId::UnfilteredTriggers => "triggers",
            RuleId::MissingConcurrency => "concurrency",
            RuleId::ExpensiveRunnerOs => "runner_os",
            RuleId::RedundantMatrix => "matrix",
            RuleId::MissingTimeout => "timeout",
            RuleId::UnpinnedAction => "security",
        }
    }
}

/// Savings breakdown for a single optimization category.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct CategorySavings {
    pub findings_count: usize,
    pub monthly_minutes_saved: f64,
    pub monthly_dollars_saved: f64,
    pub annual_hours_saved: f64,
    pub annual_dollars_saved: f64,
}

/// A single cost-optimization finding in a workflow file.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct Finding {
    pub rule_id: RuleId,
    pub severity: Severity,
    pub workflow_file: String,
    pub job_id: Option<String>,
    pub title: String,
    pub description: String,
    pub estimated_monthly_minutes_saved: f64,
    pub estimated_monthly_dollars_saved: f64,
    pub auto_fixable: bool,
    pub fix_hint: String,
}

/// Aggregated repository analysis report.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct RepoReport {
    pub target: String,
    pub workflows_scanned: usize,
    pub total_findings: usize,
    pub auto_fixable_count: usize,
    pub estimated_monthly_minutes_saved: f64,
    pub estimated_monthly_dollars_saved: f64,
    pub estimated_annual_hours_saved: f64,
    pub estimated_annual_dollars_saved: f64,
    pub total_annual_co2_kg_saved: f64,
    pub savings_by_category: BTreeMap<String, CategorySavings>,
    pub findings: Vec<Finding>,
}

impl RepoReport {
    /// Construct a `RepoReport` from scan results, computing summary totals.
    pub fn new(
        target: impl Into<String>,
        workflows_scanned: usize,
        findings: Vec<Finding>,
    ) -> Self {
        let total_findings = findings.len();
        let auto_fixable_count = findings.iter().filter(|f| f.auto_fixable).count();
        let estimated_monthly_minutes_saved = round1(
            findings
                .iter()
                .map(|f| f.estimated_monthly_minutes_saved)
                .sum(),
        );
        let estimated_monthly_dollars_saved = round2(
            findings
                .iter()
                .map(|f| f.estimated_monthly_dollars_saved)
                .sum(),
        );
        let estimated_annual_hours_saved = round1((estimated_monthly_minutes_saved * 12.0) / 60.0);
        let estimated_annual_dollars_saved = round2(estimated_monthly_dollars_saved * 12.0);
        let total_annual_co2_kg_saved =
            round2((estimated_monthly_minutes_saved * 12.0 * CO2_GRAMS_PER_RUNNER_MIN) / 1000.0);

        let mut raw_totals: BTreeMap<&'static str, (usize, f64, f64)> = SAVINGS_CATEGORIES
            .iter()
            .map(|&cat| (cat, (0usize, 0.0f64, 0.0f64)))
            .collect();

        for finding in &findings {
            let entry = raw_totals
                .entry(finding.rule_id.category())
                .or_insert((0, 0.0, 0.0));
            entry.0 += 1;
            entry.1 += finding.estimated_monthly_minutes_saved;
            entry.2 += finding.estimated_monthly_dollars_saved;
        }

        let savings_by_category = raw_totals
            .into_iter()
            .map(|(cat, (count, min_sum, usd_sum))| {
                let monthly_minutes_saved = round1(min_sum);
                let monthly_dollars_saved = round2(usd_sum);
                (
                    cat.to_string(),
                    CategorySavings {
                        findings_count: count,
                        monthly_minutes_saved,
                        monthly_dollars_saved,
                        annual_hours_saved: round1((monthly_minutes_saved * 12.0) / 60.0),
                        annual_dollars_saved: round2(monthly_dollars_saved * 12.0),
                    },
                )
            })
            .collect();

        Self {
            target: target.into(),
            workflows_scanned,
            total_findings,
            auto_fixable_count,
            estimated_monthly_minutes_saved,
            estimated_monthly_dollars_saved,
            estimated_annual_hours_saved,
            estimated_annual_dollars_saved,
            total_annual_co2_kg_saved,
            savings_by_category,
            findings,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
enum RunnerOs {
    Ubuntu,
    Windows,
    Macos,
}

impl RunnerOs {
    fn from_runs_on(val: Option<&Yaml>) -> Self {
        let text = yaml_to_lower_string(val);
        if text.contains("macos") {
            RunnerOs::Macos
        } else if text.contains("windows") {
            RunnerOs::Windows
        } else {
            RunnerOs::Ubuntu
        }
    }

    fn rate_usd(self) -> f64 {
        match self {
            RunnerOs::Ubuntu => UBUNTU_RATE_USD,
            RunnerOs::Windows => WINDOWS_RATE_USD,
            RunnerOs::Macos => MACOS_RATE_USD,
        }
    }

    fn label(self) -> &'static str {
        match self {
            RunnerOs::Ubuntu => "ubuntu",
            RunnerOs::Windows => "windows",
            RunnerOs::Macos => "macos",
        }
    }
}

fn round1(v: f64) -> f64 {
    (v * 10.0).round() / 10.0
}

fn round2(v: f64) -> f64 {
    (v * 100.0).round() / 100.0
}

fn yaml_to_lower_string(val: Option<&Yaml>) -> String {
    match val {
        Some(Yaml::String(s)) => s.to_lowercase(),
        Some(Yaml::Array(seq)) => seq
            .iter()
            .filter_map(|v| v.as_str())
            .collect::<Vec<_>>()
            .join(" ")
            .to_lowercase(),
        _ => String::new(),
    }
}

fn hash_get<'a>(map: &'a Hash, key: &str) -> Option<&'a Yaml> {
    map.get(&Yaml::String(key.to_string()))
}

fn hash_contains(map: &Hash, key: &str) -> bool {
    map.contains_key(&Yaml::String(key.to_string()))
}

fn is_yaml_null(val: &Yaml) -> bool {
    matches!(val, Yaml::Null | Yaml::BadValue)
}

/// Extract the `on:` trigger mapping, handling string, sequence, mapping, or YAML 1.1 `true` key.
fn get_triggers(root: &Hash) -> Vec<(String, Option<&Yaml>)> {
    let raw = hash_get(root, "on").or_else(|| root.get(&Yaml::Boolean(true)));
    match raw {
        Some(Yaml::String(s)) => vec![(s.clone(), None)],
        Some(Yaml::Array(seq)) => seq
            .iter()
            .filter_map(|v| v.as_str().map(|s| (s.to_string(), None)))
            .collect(),
        Some(Yaml::Hash(m)) => m
            .iter()
            .filter_map(|(k, v)| k.as_str().map(|s| (s.to_string(), Some(v))))
            .collect(),
        _ => Vec::new(),
    }
}

fn is_commit_sha(ref_str: &str) -> bool {
    (ref_str.len() == 40 || ref_str.len() == 64) && ref_str.bytes().all(|b| b.is_ascii_hexdigit())
}

fn parse_major_version(ref_str: &str) -> Option<u32> {
    let trimmed = ref_str.trim_start_matches(['v', 'V']);
    let major = trimmed.split('.').next()?;
    if major.is_empty() || !major.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    major.parse::<u32>().ok()
}

fn stale_action_min_major(action_lower: &str) -> Option<u32> {
    match action_lower {
        "actions/checkout" => Some(4),
        "actions/setup-node" => Some(4),
        "actions/setup-python" => Some(5),
        "actions/setup-go" => Some(5),
        "actions/setup-java" => Some(4),
        "actions/cache" => Some(4),
        "actions/upload-artifact" => Some(4),
        "actions/download-artifact" => Some(4),
        "docker/build-push-action" => Some(5),
        _ => None,
    }
}

fn check_unpinned_action(uses: &str) -> Option<(String, String)> {
    if uses.is_empty() || uses.starts_with("./") || uses.starts_with("docker://") {
        return None;
    }
    let Some((action_name, ref_part)) = uses.split_once('@') else {
        return Some((
            "has no version tag or commit SHA".to_string(),
            format!("Pin `{uses}` to a full 40-character commit SHA."),
        ));
    };
    let ref_clean = ref_part.trim();
    if ref_clean.is_empty() {
        return Some((
            "has an empty version ref".to_string(),
            format!("Pin `{action_name}` to a full 40-character commit SHA."),
        ));
    }
    if is_commit_sha(ref_clean) {
        return None;
    }
    let ref_lower = ref_clean.to_lowercase();
    if matches!(
        ref_lower.as_str(),
        "main" | "master" | "head" | "latest" | "dev" | "develop"
    ) {
        return Some((
            format!("uses mutable branch ref `@{ref_clean}`"),
            format!(
                "Pin `{action_name}` to a full 40-character commit SHA instead of `@{ref_clean}`."
            ),
        ));
    }
    let action_lower = action_name.to_lowercase();
    if action_lower.starts_with("actions/")
        || action_lower.starts_with("github/")
        || action_lower.starts_with("docker/")
    {
        if let Some(min_major) = stale_action_min_major(&action_lower) {
            if let Some(major) = parse_major_version(ref_clean) {
                if major < min_major {
                    return Some((
                        format!("uses outdated major version `@{ref_clean}` (`@v{min_major}`+ recommended)"),
                        format!("Upgrade `{action_name}` to `@v{min_major}` or pin to a full commit SHA."),
                    ));
                }
            }
        }
        return None;
    }
    Some((
        format!("uses mutable tag `@{ref_clean}` instead of a commit SHA"),
        format!("Pin `{action_name}` to a full 40-character commit SHA (e.g., `{action_name}@<sha> # {ref_clean}`)."),
    ))
}

fn dependency_setup_info(uses_base: &str) -> Option<(&'static str, &'static str)> {
    match uses_base {
        "actions/setup-node" => Some(("npm", "node_modules / npm")),
        "actions/setup-python" => Some(("pip", "pip")),
        "actions/setup-go" => Some(("true", "Go modules")),
        "actions/setup-java" => Some(("maven", "Maven/Gradle")),
        _ => None,
    }
}

fn job_uses_explicit_cache(steps: &[Yaml]) -> bool {
    steps.iter().any(|step| {
        let Some(m) = step.as_hash() else {
            return false;
        };
        let uses = hash_get(m, "uses")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_lowercase();
        uses.starts_with("actions/cache") || uses.starts_with("swatinem/rust-cache")
    })
}

fn job_has_os_requirement(steps: &[Yaml], os: RunnerOs) -> bool {
    let signals = match os {
        RunnerOs::Macos => MACOS_SIGNALS,
        RunnerOs::Windows => WINDOWS_SIGNALS,
        RunnerOs::Ubuntu => return true,
    };

    steps.iter().any(|step| {
        let Some(m) = step.as_hash() else {
            return false;
        };
        let mut blob = String::new();
        for key in ["name", "run", "uses", "shell"] {
            if let Some(s) = hash_get(m, key).and_then(|v| v.as_str()) {
                blob.push_str(&s.to_lowercase());
                blob.push(' ');
            }
        }
        signals.iter().any(|sig| blob.contains(sig))
    })
}

fn is_lint_typecheck_docs_job(job_id: &str, job: &Hash, steps: &[Yaml]) -> bool {
    let job_name = hash_get(job, "name").and_then(|v| v.as_str()).unwrap_or("");
    let header = format!("{job_id} {job_name}").to_lowercase();
    if NON_MATRIX_JOB_KEYWORDS.iter().any(|kw| header.contains(kw)) {
        return true;
    }

    steps.iter().any(|step| {
        let Some(m) = step.as_hash() else {
            return false;
        };
        let name = hash_get(m, "name").and_then(|v| v.as_str()).unwrap_or("");
        let run = hash_get(m, "run").and_then(|v| v.as_str()).unwrap_or("");
        let blob = format!("{name} {run}").to_lowercase();
        NON_MATRIX_JOB_KEYWORDS.iter().any(|kw| blob.contains(kw))
    })
}

fn scan_matrix_expensive_oses(val: &Yaml, found: &mut BTreeSet<RunnerOs>) {
    match val {
        Yaml::String(s) => {
            let low = s.to_lowercase();
            if low.contains("macos") {
                found.insert(RunnerOs::Macos);
            }
            if low.contains("windows") {
                found.insert(RunnerOs::Windows);
            }
        }
        Yaml::Array(seq) => {
            for item in seq {
                scan_matrix_expensive_oses(item, found);
            }
        }
        Yaml::Hash(m) => {
            for (_, v) in m {
                scan_matrix_expensive_oses(v, found);
            }
        }
        _ => {}
    }
}

fn has_path_filter(trig_val: Option<&Yaml>) -> bool {
    let Some(Yaml::Hash(m)) = trig_val else {
        return false;
    };
    hash_contains(m, "paths") || hash_contains(m, "paths-ignore")
}

fn has_cancel_in_progress(root: &Hash) -> bool {
    let Some(conc) = hash_get(root, "concurrency").and_then(|v| v.as_hash()) else {
        return false;
    };
    match hash_get(conc, "cancel-in-progress") {
        Some(Yaml::Boolean(b)) => *b,
        Some(Yaml::String(s)) => {
            let trimmed = s.trim();
            trimmed.eq_ignore_ascii_case("true") || trimmed.contains("${{")
        }
        _ => false,
    }
}

/// Analyze a single workflow YAML string and return all cost-optimization findings.
pub fn analyze_workflow_str(content: &str, rel_path: &str) -> Vec<Finding> {
    let Ok(docs) = YamlLoader::load_from_str(content) else {
        return Vec::new();
    };
    let Some(Yaml::Hash(root)) = docs.into_iter().next() else {
        return Vec::new();
    };

    let Some(jobs) = hash_get(&root, "jobs").and_then(|v| v.as_hash()) else {
        return Vec::new();
    };

    let mut findings = Vec::new();
    let triggers = get_triggers(&root);

    let job_rates: Vec<f64> = jobs
        .values()
        .filter_map(|v| v.as_hash())
        .map(|j| RunnerOs::from_runs_on(hash_get(j, "runs-on")).rate_usd())
        .collect();
    let avg_rate = if job_rates.is_empty() {
        UBUNTU_RATE_USD
    } else {
        job_rates.iter().sum::<f64>() / job_rates.len() as f64
    };

    // 1. Missing concurrency.cancel-in-progress on push / pull_request
    let has_pr_or_push = triggers.iter().any(|(name, _)| {
        matches!(
            name.as_str(),
            "pull_request" | "pull_request_target" | "push"
        )
    });
    let has_cancel = has_cancel_in_progress(&root);

    if has_pr_or_push && !has_cancel {
        let saved_min = round1(DEFAULT_RUNS_PER_MONTH * 0.15 * DEFAULT_AVG_JOB_MINUTES);
        let saved_usd = round2(saved_min * avg_rate);
        findings.push(Finding {
            rule_id: RuleId::MissingConcurrency,
            severity: if saved_usd >= 5.0 {
                Severity::High
            } else {
                Severity::Medium
            },
            workflow_file: rel_path.to_string(),
            job_id: None,
            title: "Missing concurrency cancel-in-progress block".to_string(),
            description: "Workflow runs on push/pull_request without `concurrency.cancel-in-progress`. Pushing quick fixes leaves outdated builds burning runner minutes.".to_string(),
            estimated_monthly_minutes_saved: saved_min,
            estimated_monthly_dollars_saved: saved_usd,
            auto_fixable: true,
            fix_hint: "Add `concurrency: { group: ..., cancel-in-progress: true }` at workflow root.".to_string(),
        });
    }

    // 2. Unfiltered push / pull_request triggers
    for trig_name in ["push", "pull_request"] {
        if let Some((_, trig_val)) = triggers.iter().find(|(name, _)| name == trig_name) {
            if !has_path_filter(*trig_val) {
                let saved_min = round1(DEFAULT_RUNS_PER_MONTH * 0.10 * DEFAULT_AVG_JOB_MINUTES);
                let saved_usd = round2(saved_min * avg_rate);
                findings.push(Finding {
                    rule_id: RuleId::UnfilteredTriggers,
                    severity: Severity::Medium,
                    workflow_file: rel_path.to_string(),
                    job_id: None,
                    title: format!("Unfiltered `{trig_name}` trigger runs on docs/README edits"),
                    description: format!(
                        "`on.{trig_name}` has no `paths` or `paths-ignore` filter, so edits to READMEs, markdown, or docs trigger the full workflow."
                    ),
                    estimated_monthly_minutes_saved: saved_min,
                    estimated_monthly_dollars_saved: saved_usd,
                    auto_fixable: true,
                    fix_hint: format!("Add `paths-ignore: ['**.md', 'docs/**']` under `on.{trig_name}`."),
                });
                break;
            }
        }
    }

    // 3. Job-level checks
    for (job_key, job_val) in jobs {
        let Some(job_id) = job_key.as_str() else {
            continue;
        };
        let Some(job) = job_val.as_hash() else {
            continue;
        };
        let steps: &[Yaml] = hash_get(job, "steps")
            .and_then(|v| v.as_vec())
            .map(Vec::as_slice)
            .unwrap_or(&[]);

        let runs_on_val = hash_get(job, "runs-on");
        let runs_on_display = runs_on_val.and_then(|v| v.as_str()).unwrap_or("unknown");
        let os_family = RunnerOs::from_runs_on(runs_on_val);
        let job_rate = os_family.rate_usd();
        let has_explicit_cache = job_uses_explicit_cache(steps);

        // 3a. Expensive runner OS (macos / windows without OS-specific steps)
        if matches!(os_family, RunnerOs::Macos | RunnerOs::Windows)
            && !job_has_os_requirement(steps, os_family)
        {
            let saved_usd = round2(
                DEFAULT_RUNS_PER_MONTH * DEFAULT_AVG_JOB_MINUTES * (job_rate - UBUNTU_RATE_USD),
            );
            let multiplier = (job_rate / UBUNTU_RATE_USD).round() as u32;
            findings.push(Finding {
                rule_id: RuleId::ExpensiveRunnerOs,
                severity: if os_family == RunnerOs::Macos {
                    Severity::High
                } else {
                    Severity::Medium
                },
                workflow_file: rel_path.to_string(),
                job_id: Some(job_id.to_string()),
                title: format!("Job `{job_id}` uses `{runs_on_display}` without OS-specific steps"),
                description: format!(
                    "`{runs_on_display}` costs ${job_rate:.3}/min vs $0.008/min for `ubuntu-latest` ({multiplier}x multiplier). No {}-only tools were detected.",
                    os_family.label()
                ),
                estimated_monthly_minutes_saved: 0.0,
                estimated_monthly_dollars_saved: saved_usd,
                auto_fixable: true,
                fix_hint: format!(
                    "Switch `jobs.{job_id}.runs-on` from `{runs_on_display}` to `ubuntu-latest`."
                ),
            });
        }

        // 3b & 3c. Dependency cache and Docker layer cache
        for step in steps {
            let Some(step_map) = step.as_hash() else {
                continue;
            };
            let uses = hash_get(step_map, "uses")
                .and_then(|v| v.as_str())
                .unwrap_or("");
            let uses_base = uses.split('@').next().unwrap_or("").to_ascii_lowercase();
            let with_cfg = hash_get(step_map, "with").and_then(|v| v.as_hash());

            if let Some((default_cache_val, label)) = dependency_setup_info(&uses_base) {
                if !has_explicit_cache {
                    let has_cache = with_cfg
                        .and_then(|w| hash_get(w, "cache"))
                        .is_some_and(|v| !is_yaml_null(v) && v.as_str() != Some(""));
                    if !has_cache {
                        let saved_min =
                            round1(DEFAULT_RUNS_PER_MONTH * DEFAULT_AVG_JOB_MINUTES * 0.35);
                        let saved_usd = round2(saved_min * job_rate);
                        findings.push(Finding {
                            rule_id: RuleId::MissingDependencyCache,
                            severity: if saved_usd >= 5.0 {
                                Severity::High
                            } else {
                                Severity::Medium
                            },
                            workflow_file: rel_path.to_string(),
                            job_id: Some(job_id.to_string()),
                            title: format!("Missing {label} dependency cache in `{job_id}`"),
                            description: format!(
                                "`{uses_base}` is used without `with.cache` or `actions/cache`. Enabling dependency caching typically cuts install time by 35-50%."
                            ),
                            estimated_monthly_minutes_saved: saved_min,
                            estimated_monthly_dollars_saved: saved_usd,
                            auto_fixable: true,
                            fix_hint: format!(
                                "Set `with.cache: '{default_cache_val}'` on `{uses_base}`."
                            ),
                        });
                    }
                }
            }

            if uses_base == "docker/build-push-action" {
                let has_docker_cache = with_cfg.is_some_and(|w| {
                    hash_get(w, "cache-from").is_some_and(|v| !is_yaml_null(v))
                        || hash_get(w, "cache-to").is_some_and(|v| !is_yaml_null(v))
                });
                if !has_docker_cache {
                    let saved_min = round1(DEFAULT_RUNS_PER_MONTH * DEFAULT_AVG_JOB_MINUTES * 0.45);
                    let saved_usd = round2(saved_min * job_rate);
                    findings.push(Finding {
                        rule_id: RuleId::MissingDockerCache,
                        severity: Severity::High,
                        workflow_file: rel_path.to_string(),
                        job_id: Some(job_id.to_string()),
                        title: format!("Missing Docker layer cache in `{job_id}`"),
                        description: "`docker/build-push-action` has no `cache-from` / `cache-to` configured. Using `type=gha` layer caching prevents rebuilding unchanged layers.".to_string(),
                        estimated_monthly_minutes_saved: saved_min,
                        estimated_monthly_dollars_saved: saved_usd,
                        auto_fixable: true,
                        fix_hint: "Add `cache-from: type=gha` and `cache-to: type=gha,mode=max`.".to_string(),
                    });
                }
            }

            if let Some((reason, fix_hint)) = check_unpinned_action(uses) {
                findings.push(Finding {
                    rule_id: RuleId::UnpinnedAction,
                    severity: Severity::Medium,
                    workflow_file: rel_path.to_string(),
                    job_id: Some(job_id.to_string()),
                    title: format!("Unpinned or stale action `{uses}` in `{job_id}`"),
                    description: format!(
                        "Step `uses: {uses}` {reason}. Mutable tags and outdated major versions risk supply-chain drift and runner deprecation failures."
                    ),
                    estimated_monthly_minutes_saved: 0.0,
                    estimated_monthly_dollars_saved: 0.0,
                    auto_fixable: false,
                    fix_hint,
                });
            }
        }

        // 3d. Missing timeout-minutes
        if !hash_contains(job, "timeout-minutes") {
            let saved_min = 60.0;
            let saved_usd = round2(saved_min * job_rate);
            findings.push(Finding {
                rule_id: RuleId::MissingTimeout,
                severity: Severity::Low,
                workflow_file: rel_path.to_string(),
                job_id: Some(job_id.to_string()),
                title: format!("Job `{job_id}` has no `timeout-minutes` (defaults to 360m)"),
                description: "Without `timeout-minutes`, a hung test or network call burns up to 6 hours of runner billing before GitHub cancels it.".to_string(),
                estimated_monthly_minutes_saved: saved_min,
                estimated_monthly_dollars_saved: saved_usd,
                auto_fixable: true,
                fix_hint: format!("Set `timeout-minutes: {DEFAULT_TIMEOUT_MINUTES}` on `jobs.{job_id}`."),
            });
        }

        // 3e. Redundant matrix (missing fail-fast: true, or multi-OS on lint/typecheck/docs)
        if let Some(strategy) = hash_get(job, "strategy").and_then(|v| v.as_hash()) {
            if let Some(matrix_val) = hash_get(strategy, "matrix") {
                if let Some(matrix_map) = matrix_val.as_hash() {
                    if !matrix_map.is_empty() {
                        let fail_fast = hash_get(strategy, "fail-fast").and_then(|v| v.as_bool());
                        let lacks_fail_fast = fail_fast != Some(true);

                        let mut expensive_oses = BTreeSet::new();
                        scan_matrix_expensive_oses(matrix_val, &mut expensive_oses);
                        let is_multi_os_non_runtime = !expensive_oses.is_empty()
                            && is_lint_typecheck_docs_job(job_id, job, steps);

                        if is_multi_os_non_runtime || lacks_fail_fast {
                            let mut reasons = Vec::new();
                            let mut hints = Vec::new();

                            if is_multi_os_non_runtime {
                                let os_list = expensive_oses
                                    .iter()
                                    .map(|o| o.label())
                                    .collect::<Vec<_>>()
                                    .join(", ");
                                reasons.push(format!(
                                    "runs a multi-OS matrix ({os_list}) on a lint/typecheck/docs job"
                                ));
                                hints.push("restrict `runs-on` / matrix to `ubuntu-latest`");
                            }
                            if lacks_fail_fast {
                                reasons.push(if fail_fast == Some(false) {
                                    "sets `fail-fast: false`".to_string()
                                } else {
                                    "omits explicit `fail-fast: true`".to_string()
                                });
                                hints.push("set `strategy.fail-fast: true`");
                            }

                            let (saved_min, saved_usd, severity) = if is_multi_os_non_runtime {
                                let min =
                                    round1(DEFAULT_RUNS_PER_MONTH * DEFAULT_AVG_JOB_MINUTES * 0.5);
                                let max_rate = expensive_oses
                                    .iter()
                                    .map(|o| o.rate_usd())
                                    .fold(UBUNTU_RATE_USD, f64::max);
                                let usd = round2(min * max_rate);
                                let sev = if expensive_oses.contains(&RunnerOs::Macos) {
                                    Severity::High
                                } else {
                                    Severity::Medium
                                };
                                (min, usd, sev)
                            } else {
                                let min =
                                    round1(DEFAULT_RUNS_PER_MONTH * 0.10 * DEFAULT_AVG_JOB_MINUTES);
                                let usd = round2(min * job_rate);
                                (min, usd, Severity::Medium)
                            };

                            findings.push(Finding {
                                rule_id: RuleId::RedundantMatrix,
                                severity,
                                workflow_file: rel_path.to_string(),
                                job_id: Some(job_id.to_string()),
                                title: format!("Matrix waste in `{job_id}` ({})", reasons.join("; ")),
                                description: format!(
                                    "Job `{job_id}` has a `strategy.matrix` that {}, multiplying runner minutes unnecessarily.",
                                    reasons.join(" and ")
                                ),
                                estimated_monthly_minutes_saved: saved_min,
                                estimated_monthly_dollars_saved: saved_usd,
                                auto_fixable: false,
                                fix_hint: format!("In `jobs.{job_id}.strategy`, {}.", hints.join(" and ")),
                            });
                        }
                    }
                }
            }
        }
    }

    findings
}

/// Discover `.github/workflows/*.{yml,yaml}` under `root`, analyze them, and return `(count, findings)`.
pub fn analyze_repo(root: &Path) -> (usize, Vec<Finding>) {
    let wf_dir = root.join(".github").join("workflows");
    if !wf_dir.is_dir() {
        return (0, Vec::new());
    }

    let mut files: Vec<PathBuf> = fs::read_dir(&wf_dir)
        .into_iter()
        .flatten()
        .filter_map(|entry| entry.ok().map(|e| e.path()))
        .filter(|path| {
            path.is_file()
                && matches!(
                    path.extension().and_then(|e| e.to_str()),
                    Some("yml" | "yaml")
                )
        })
        .collect();
    files.sort();

    let mut all_findings = Vec::new();
    for path in &files {
        let Ok(content) = fs::read_to_string(path) else {
            continue;
        };
        let rel = path
            .strip_prefix(root)
            .unwrap_or(path)
            .to_string_lossy()
            .replace('\\', "/");
        all_findings.extend(analyze_workflow_str(&content, &rel));
    }

    (files.len(), all_findings)
}

fn default_paths_ignore_value() -> Yaml {
    Yaml::Array(vec![
        Yaml::String("**.md".to_string()),
        Yaml::String("docs/**".to_string()),
        Yaml::String("LICENSE".to_string()),
    ])
}

/// Apply safe YAML fixes to a workflow string and return `(optimized_yaml, applied_changes)`.
/// Returns the original content untouched if no changes are needed.
pub fn optimize_workflow_str(content: &str) -> (String, Vec<String>) {
    let Ok(docs) = YamlLoader::load_from_str(content) else {
        return (content.to_string(), Vec::new());
    };
    let Some(Yaml::Hash(mut root)) = docs.into_iter().next() else {
        return (content.to_string(), Vec::new());
    };

    // Normalize YAML 1.1 `true` key to `"on"`
    if let Some(on_val) = root.remove(&Yaml::Boolean(true)) {
        if !hash_contains(&root, "on") {
            root.insert(Yaml::String("on".to_string()), on_val);
        }
    }

    let mut changes = Vec::new();
    let triggers = get_triggers(&root);
    let has_pr_or_push = triggers.iter().any(|(name, _)| {
        matches!(
            name.as_str(),
            "pull_request" | "pull_request_target" | "push"
        )
    });

    // 1. Add concurrency block if missing
    if has_pr_or_push {
        let has_cancel = has_cancel_in_progress(&root);

        if !has_cancel {
            let conc_key = Yaml::String("concurrency".to_string());
            match root.get_mut(&conc_key) {
                Some(Yaml::Hash(existing)) => {
                    if !hash_contains(existing, "group") {
                        existing.insert(
                            Yaml::String("group".to_string()),
                            Yaml::String("${{ github.workflow }}-${{ github.ref }}".to_string()),
                        );
                    }
                    existing.insert(
                        Yaml::String("cancel-in-progress".to_string()),
                        Yaml::Boolean(true),
                    );
                }
                Some(Yaml::String(group_name)) if !group_name.trim().is_empty() => {
                    let mut conc = Hash::new();
                    conc.insert(
                        Yaml::String("group".to_string()),
                        Yaml::String(group_name.trim().to_string()),
                    );
                    conc.insert(
                        Yaml::String("cancel-in-progress".to_string()),
                        Yaml::Boolean(true),
                    );
                    root.insert(conc_key, Yaml::Hash(conc));
                }
                _ => {
                    let mut conc = Hash::new();
                    conc.insert(
                        Yaml::String("group".to_string()),
                        Yaml::String("${{ github.workflow }}-${{ github.ref }}".to_string()),
                    );
                    conc.insert(
                        Yaml::String("cancel-in-progress".to_string()),
                        Yaml::Boolean(true),
                    );
                    root.insert(conc_key, Yaml::Hash(conc));
                }
            }
            changes.push("Added concurrency.cancel-in-progress: true".to_string());
        }
    }

    // 2. Add paths-ignore on unfiltered push / pull_request triggers
    if let Some(on_val) = root.get_mut(&Yaml::String("on".to_string())) {
        match on_val {
            Yaml::String(trig) if trig == "push" || trig == "pull_request" => {
                let trig_name = trig.clone();
                let mut inner = Hash::new();
                inner.insert(
                    Yaml::String("paths-ignore".to_string()),
                    default_paths_ignore_value(),
                );
                let mut outer = Hash::new();
                outer.insert(Yaml::String(trig_name.clone()), Yaml::Hash(inner));
                *on_val = Yaml::Hash(outer);
                changes.push(format!("Added paths-ignore filter to on.{trig_name}"));
            }
            Yaml::Array(seq) => {
                let needs_filter = seq
                    .iter()
                    .any(|item| matches!(item.as_str(), Some("push" | "pull_request")));
                if needs_filter {
                    let mut outer = Hash::new();
                    for item in seq.iter() {
                        let Some(name) = item.as_str() else {
                            continue;
                        };
                        if name == "push" || name == "pull_request" {
                            let mut inner = Hash::new();
                            inner.insert(
                                Yaml::String("paths-ignore".to_string()),
                                default_paths_ignore_value(),
                            );
                            outer.insert(Yaml::String(name.to_string()), Yaml::Hash(inner));
                            changes.push(format!("Added paths-ignore filter to on.{name}"));
                        } else {
                            outer.insert(Yaml::String(name.to_string()), Yaml::Hash(Hash::new()));
                        }
                    }
                    *on_val = Yaml::Hash(outer);
                }
            }
            Yaml::Hash(on_map) => {
                for trig in ["push", "pull_request"] {
                    let key = Yaml::String(trig.to_string());
                    if let Some(cfg) = on_map.get_mut(&key) {
                        if is_yaml_null(cfg) {
                            let mut inner = Hash::new();
                            inner.insert(
                                Yaml::String("paths-ignore".to_string()),
                                default_paths_ignore_value(),
                            );
                            *cfg = Yaml::Hash(inner);
                            changes.push(format!("Added paths-ignore filter to on.{trig}"));
                        } else if let Some(cfg_map) = cfg.as_mut_hash() {
                            if !hash_contains(cfg_map, "paths")
                                && !hash_contains(cfg_map, "paths-ignore")
                            {
                                cfg_map.insert(
                                    Yaml::String("paths-ignore".to_string()),
                                    default_paths_ignore_value(),
                                );
                                changes.push(format!("Added paths-ignore filter to on.{trig}"));
                            }
                        }
                    }
                }
            }
            _ => {}
        }
    }

    // 3. Optimize jobs
    if let Some(jobs) = root
        .get_mut(&Yaml::String("jobs".to_string()))
        .and_then(|v| v.as_mut_hash())
    {
        for (job_key, job_val) in jobs.iter_mut() {
            let Some(job_id) = job_key.as_str().map(str::to_string) else {
                continue;
            };
            let Some(job) = job_val.as_mut_hash() else {
                continue;
            };

            let (os_fam, runs_on_display) = {
                let runs_on_val = hash_get(job, "runs-on");
                let display = runs_on_val
                    .and_then(|v| v.as_str())
                    .unwrap_or("unknown")
                    .to_string();
                (RunnerOs::from_runs_on(runs_on_val), display)
            };

            let has_os_req = {
                let steps = hash_get(job, "steps")
                    .and_then(|v| v.as_vec())
                    .map(Vec::as_slice)
                    .unwrap_or(&[]);
                job_has_os_requirement(steps, os_fam)
            };

            // 3a. Switch expensive runner OS to ubuntu-latest if no OS-specific steps
            if matches!(os_fam, RunnerOs::Macos | RunnerOs::Windows) && !has_os_req {
                job.insert(
                    Yaml::String("runs-on".to_string()),
                    Yaml::String("ubuntu-latest".to_string()),
                );
                changes.push(format!(
                    "Switched jobs.{job_id}.runs-on from {runs_on_display} to ubuntu-latest"
                ));
            }

            // 3b. Dependency & Docker caching
            let has_explicit_cache = hash_get(job, "steps")
                .and_then(|v| v.as_vec())
                .is_some_and(|s| job_uses_explicit_cache(s));

            if let Some(steps) = job
                .get_mut(&Yaml::String("steps".to_string()))
                .and_then(|v| v.as_mut_vec())
            {
                for step in steps.iter_mut() {
                    let Some(step_map) = step.as_mut_hash() else {
                        continue;
                    };
                    let uses_base = hash_get(step_map, "uses")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .split('@')
                        .next()
                        .unwrap_or("")
                        .to_ascii_lowercase();

                    if let Some((cache_val, _)) = dependency_setup_info(&uses_base) {
                        if !has_explicit_cache {
                            let with_key = Yaml::String("with".to_string());
                            if step_map.get(&with_key).is_none_or(is_yaml_null) {
                                step_map.insert(with_key.clone(), Yaml::Hash(Hash::new()));
                            }
                            if let Some(with_map) =
                                step_map.get_mut(&with_key).and_then(|v| v.as_mut_hash())
                            {
                                let has_cache = hash_get(with_map, "cache")
                                    .is_some_and(|v| !is_yaml_null(v) && v.as_str() != Some(""));
                                if !has_cache {
                                    with_map.insert(
                                        Yaml::String("cache".to_string()),
                                        Yaml::String(cache_val.to_string()),
                                    );
                                    changes.push(format!(
                                        "Enabled cache: {cache_val} on {uses_base} in {job_id}"
                                    ));
                                }
                            }
                        }
                    }

                    if uses_base == "docker/build-push-action" {
                        let with_key = Yaml::String("with".to_string());
                        if step_map.get(&with_key).is_none_or(is_yaml_null) {
                            step_map.insert(with_key.clone(), Yaml::Hash(Hash::new()));
                        }
                        if let Some(with_map) =
                            step_map.get_mut(&with_key).and_then(|v| v.as_mut_hash())
                        {
                            let has_docker_cache = hash_get(with_map, "cache-from")
                                .is_some_and(|v| !is_yaml_null(v))
                                || hash_get(with_map, "cache-to").is_some_and(|v| !is_yaml_null(v));
                            if !has_docker_cache {
                                with_map.insert(
                                    Yaml::String("cache-from".to_string()),
                                    Yaml::String("type=gha".to_string()),
                                );
                                with_map.insert(
                                    Yaml::String("cache-to".to_string()),
                                    Yaml::String("type=gha,mode=max".to_string()),
                                );
                                changes.push(format!("Enabled GHA Docker layer cache in {job_id}"));
                            }
                        }
                    }
                }
            }

            // 3c. Add timeout-minutes if missing
            if !hash_contains(job, "timeout-minutes") {
                job.insert(
                    Yaml::String("timeout-minutes".to_string()),
                    Yaml::Integer(DEFAULT_TIMEOUT_MINUTES),
                );
                changes.push(format!(
                    "Set timeout-minutes: {DEFAULT_TIMEOUT_MINUTES} on jobs.{job_id}"
                ));
            }
        }
    }

    if changes.is_empty() {
        return (content.to_string(), Vec::new());
    }

    let mut out = String::new();
    let mut emitter = YamlEmitter::new(&mut out);
    if emitter.dump(&Yaml::Hash(root)).is_err() {
        return (content.to_string(), Vec::new());
    }
    if !out.ends_with('\n') {
        out.push('\n');
    }
    (out, changes)
}

/// Render a concise, readable terminal ROI summary.
pub fn format_terminal(report: &RepoReport) -> String {
    let mut lines = vec![
        format!("CI Cost Profiler & Auto-Optimizer — {}", report.target),
        format!(
            "Workflows scanned: {} | Findings: {} ({} auto-fixable)",
            report.workflows_scanned, report.total_findings, report.auto_fixable_count
        ),
        format!(
            "Estimated savings: ~{:.1} min/mo (~${:.2}/mo) | ~{:.1} hours/yr (~${:.2}/yr, ~{:.2} kg CO2/yr)",
            report.estimated_monthly_minutes_saved,
            report.estimated_monthly_dollars_saved,
            report.estimated_annual_hours_saved,
            report.estimated_annual_dollars_saved,
            report.total_annual_co2_kg_saved
        ),
        String::new(),
    ];

    if report.findings.is_empty() {
        lines.push("No cost optimization issues found.".to_string());
        return lines.join("\n");
    }

    let active_categories: Vec<(&String, &CategorySavings)> = report
        .savings_by_category
        .iter()
        .filter(|(_, s)| s.findings_count > 0)
        .collect();
    if !active_categories.is_empty() {
        lines.push("Savings breakdown by category:".to_string());
        for (cat, stats) in active_categories {
            lines.push(format!(
                "  - {}: {} finding(s), ~${:.2}/mo (~${:.2}/yr, ~{:.1} hours/yr)",
                cat,
                stats.findings_count,
                stats.monthly_dollars_saved,
                stats.annual_dollars_saved,
                stats.annual_hours_saved
            ));
        }
        lines.push(String::new());
    }

    for (idx, f) in report.findings.iter().enumerate() {
        let loc = match &f.job_id {
            Some(job) => format!("{} [{}]", f.workflow_file, job),
            None => f.workflow_file.clone(),
        };
        lines.push(format!(
            "{}. [{}] {} ({})\n   Est. savings: ~{:.1} min/mo (~${:.2}/mo)\n   Fix: {}",
            idx + 1,
            f.severity,
            f.title,
            loc,
            f.estimated_monthly_minutes_saved,
            f.estimated_monthly_dollars_saved,
            f.fix_hint
        ));
    }

    lines.join("\n")
}

/// Render a Markdown PR comment / GitHub Step Summary ROI report.
pub fn format_markdown(report: &RepoReport) -> String {
    let mut lines = vec![
        "## CI Cost Profiler & Auto-Optimizer Report".to_string(),
        String::new(),
        format!("- **Workflows scanned:** {}", report.workflows_scanned),
        format!(
            "- **Findings:** {} ({} auto-fixable)",
            report.total_findings, report.auto_fixable_count
        ),
        format!(
            "- **Estimated monthly savings:** **~${:.2}/mo** (~{:.1} min/mo)",
            report.estimated_monthly_dollars_saved, report.estimated_monthly_minutes_saved
        ),
        format!(
            "- **Estimated annual savings:** **~${:.2}/yr** (~{:.1} hours/yr, ~{:.2} kg CO2/yr)",
            report.estimated_annual_dollars_saved,
            report.estimated_annual_hours_saved,
            report.total_annual_co2_kg_saved
        ),
        String::new(),
    ];

    if report.findings.is_empty() {
        lines.push("All scanned workflows are optimized.".to_string());
        return lines.join("\n");
    }

    let active_categories: Vec<(&String, &CategorySavings)> = report
        .savings_by_category
        .iter()
        .filter(|(_, s)| s.findings_count > 0)
        .collect();
    if !active_categories.is_empty() {
        lines.push("### Savings Breakdown by Category".to_string());
        lines.push(String::new());
        lines.push("| Category | Findings | Monthly Savings | Annualized Savings |".to_string());
        lines.push("| --- | --- | --- | --- |".to_string());
        for (cat, stats) in active_categories {
            lines.push(format!(
                "| `{}` | {} | ~${:.2}/mo ({:.0}m) | ~${:.2}/yr ({:.1}h) |",
                cat,
                stats.findings_count,
                stats.monthly_dollars_saved,
                stats.monthly_minutes_saved,
                stats.annual_dollars_saved,
                stats.annual_hours_saved
            ));
        }
        lines.push(String::new());
    }

    lines.push("| Severity | Workflow | Job | Issue | Est. Savings/mo |".to_string());
    lines.push("| --- | --- | --- | --- | --- |".to_string());

    for f in &report.findings {
        let job = match &f.job_id {
            Some(j) => format!("`{j}`"),
            None => "—".to_string(),
        };
        lines.push(format!(
            "| {} | `{}` | {} | {} | ~${:.2} ({:.0}m) |",
            f.severity,
            f.workflow_file,
            job,
            f.title,
            f.estimated_monthly_dollars_saved,
            f.estimated_monthly_minutes_saved
        ));
    }

    lines.join("\n")
}

/// Render a pretty-printed JSON ROI report.
pub fn format_json(report: &RepoReport) -> String {
    serde_json::to_string_pretty(report).unwrap_or_else(|_| "{}".to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    const CLEAN_WORKFLOW: &str = r#"
name: Clean CI
on:
  push:
    paths-ignore:
      - '**.md'
      - 'docs/**'
  pull_request:
    paths-ignore:
      - '**.md'
concurrency:
  group: ${{ github.workflow }}-${{ github.ref }}
  cancel-in-progress: true
jobs:
  test:
    runs-on: ubuntu-latest
    timeout-minutes: 20
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with:
          node-version: '20'
          cache: 'npm'
      - run: npm test
"#;

    #[test]
    fn clean_workflow_has_zero_findings() {
        let findings = analyze_workflow_str(CLEAN_WORKFLOW, ".github/workflows/ci.yml");
        assert!(
            findings.is_empty(),
            "Expected 0 findings on clean workflow, got: {findings:?}"
        );
    }

    #[test]
    fn detects_missing_concurrency_and_unfiltered_triggers() {
        let yaml = r#"
name: Basic
on: [push, pull_request]
jobs:
  build:
    runs-on: ubuntu-latest
    timeout-minutes: 15
    steps:
      - run: echo ok
"#;
        let findings = analyze_workflow_str(yaml, ".github/workflows/basic.yml");
        let rules: Vec<RuleId> = findings.iter().map(|f| f.rule_id).collect();
        assert!(rules.contains(&RuleId::MissingConcurrency));
        assert!(rules.contains(&RuleId::UnfilteredTriggers));
        assert_eq!(findings.len(), 2);
    }

    #[test]
    fn detects_missing_dependency_and_docker_cache() {
        let yaml = r#"
name: Caches
on:
  push:
    paths: ['src/**']
concurrency:
  group: ci
  cancel-in-progress: true
jobs:
  build:
    runs-on: ubuntu-latest
    timeout-minutes: 20
    steps:
      - uses: actions/setup-node@v4
      - uses: actions/setup-python@v5
      - uses: actions/setup-go@v5
      - uses: actions/setup-java@v4
      - uses: docker/build-push-action@v5
        with:
          push: false
"#;
        let findings = analyze_workflow_str(yaml, ".github/workflows/cache.yml");
        let dep_count = findings
            .iter()
            .filter(|f| f.rule_id == RuleId::MissingDependencyCache)
            .count();
        let docker_count = findings
            .iter()
            .filter(|f| f.rule_id == RuleId::MissingDockerCache)
            .count();
        assert_eq!(dep_count, 4);
        assert_eq!(docker_count, 1);
    }

    #[test]
    fn detects_expensive_runner_os_unless_os_specific() {
        let wasteful = r#"
name: Waste
on:
  workflow_dispatch:
jobs:
  unit:
    runs-on: macos-14
    timeout-minutes: 10
    steps:
      - run: pytest
  win_unit:
    runs-on: windows-latest
    timeout-minutes: 10
    steps:
      - run: cargo test
"#;
        let findings = analyze_workflow_str(wasteful, ".github/workflows/os.yml");
        let os_findings: Vec<&Finding> = findings
            .iter()
            .filter(|f| f.rule_id == RuleId::ExpensiveRunnerOs)
            .collect();
        assert_eq!(os_findings.len(), 2);
        assert_eq!(os_findings[0].severity, Severity::High);
        assert_eq!(os_findings[1].severity, Severity::Medium);

        let justified = r#"
name: Justified
on:
  workflow_dispatch:
jobs:
  ios:
    runs-on: macos-14
    timeout-minutes: 30
    steps:
      - run: xcodebuild -scheme App test
  win:
    runs-on: windows-latest
    timeout-minutes: 30
    steps:
      - run: choco install foo && powershell -File build.ps1
"#;
        let justified_findings = analyze_workflow_str(justified, ".github/workflows/justified.yml");
        assert!(justified_findings.is_empty());
    }

    #[test]
    fn detects_missing_timeout() {
        let yaml = r#"
name: NoTimeout
on:
  workflow_dispatch:
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - run: echo hi
"#;
        let findings = analyze_workflow_str(yaml, ".github/workflows/timeout.yml");
        assert_eq!(findings.len(), 1);
        assert_eq!(findings[0].rule_id, RuleId::MissingTimeout);
        assert_eq!(findings[0].severity, Severity::Low);
    }

    #[test]
    fn detects_redundant_matrix_fail_fast_and_multi_os_lint() {
        let yaml = r#"
name: Matrix
on:
  workflow_dispatch:
jobs:
  lint:
    runs-on: ${{ matrix.os }}
    timeout-minutes: 15
    strategy:
      fail-fast: false
      matrix:
        os: [ubuntu-latest, macos-latest, windows-latest]
    steps:
      - run: ruff check .
  test_no_fail_fast:
    runs-on: ubuntu-latest
    timeout-minutes: 15
    strategy:
      matrix:
        node: [18, 20]
    steps:
      - run: npm test
"#;
        let findings = analyze_workflow_str(yaml, ".github/workflows/matrix.yml");
        let matrix_findings: Vec<&Finding> = findings
            .iter()
            .filter(|f| f.rule_id == RuleId::RedundantMatrix)
            .collect();
        assert_eq!(matrix_findings.len(), 2);
        assert_eq!(matrix_findings[0].severity, Severity::High);
        assert_eq!(matrix_findings[1].severity, Severity::Medium);
    }

    #[test]
    fn optimizer_fixes_and_is_idempotent() {
        let dirty = r#"
name: Dirty
on:
  push:
  pull_request:
jobs:
  ci:
    runs-on: macos-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
      - uses: docker/build-push-action@v5
      - run: npm test
"#;
        let (optimized, changes) = optimize_workflow_str(dirty);
        assert!(
            changes.len() >= 5,
            "Expected multiple fixes, got: {changes:?}"
        );

        let post_findings = analyze_workflow_str(&optimized, ".github/workflows/dirty.yml");
        assert!(
            post_findings.is_empty(),
            "Optimized workflow should have 0 findings, got: {post_findings:?}"
        );

        let (second_pass, second_changes) = optimize_workflow_str(&optimized);
        assert!(
            second_changes.is_empty(),
            "Optimizer must be idempotent, got: {second_changes:?}"
        );
        assert_eq!(second_pass, optimized);
    }

    #[test]
    fn formatting_outputs_json_markdown_and_terminal() {
        let yaml = r#"
name: FormatTest
on: push
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - run: echo test
"#;
        let findings = analyze_workflow_str(yaml, ".github/workflows/fmt.yml");
        let report = RepoReport::new("owner/repo", 1, findings);

        let json = format_json(&report);
        let parsed: serde_json::Value = serde_json::from_str(&json).expect("valid json");
        assert_eq!(parsed["target"], "owner/repo");
        assert_eq!(parsed["workflows_scanned"], 1);
        assert_eq!(parsed["total_findings"], 3);
        assert_eq!(
            parsed["estimated_annual_dollars_saved"],
            round2(report.estimated_monthly_dollars_saved * 12.0)
        );
        assert_eq!(
            parsed["estimated_annual_hours_saved"],
            round1((report.estimated_monthly_minutes_saved * 12.0) / 60.0)
        );
        assert_eq!(
            parsed["total_annual_co2_kg_saved"],
            round2(
                (report.estimated_monthly_minutes_saved * 12.0 * CO2_GRAMS_PER_RUNNER_MIN) / 1000.0
            )
        );
        for cat in SAVINGS_CATEGORIES {
            assert!(
                parsed["savings_by_category"].get(*cat).is_some(),
                "Missing category {cat} in JSON"
            );
        }

        let md = format_markdown(&report);
        assert!(md.contains("## CI Cost Profiler & Auto-Optimizer Report"));
        assert!(md.contains("Estimated annual savings:"));
        assert!(md.contains("kg CO2/yr"));
        assert!(md.contains("### Savings Breakdown by Category"));
        assert!(md.contains("| Severity | Workflow | Job | Issue | Est. Savings/mo |"));
        assert!(md.contains(".github/workflows/fmt.yml"));

        let term = format_terminal(&report);
        assert!(term.contains("CI Cost Profiler & Auto-Optimizer — owner/repo"));
        assert!(term.contains("Workflows scanned: 1 | Findings: 3"));
        assert!(term.contains("hours/yr"));
        assert!(term.contains("kg CO2/yr"));
        assert!(term.contains("Savings breakdown by category:"));
    }

    #[test]
    fn report_computes_annualized_savings_and_category_breakdown() {
        let yaml = r#"
name: BreakdownTest
on: push
jobs:
  build:
    runs-on: macos-latest
    steps:
      - uses: actions/checkout@v2
      - uses: actions/setup-node@v4
      - run: npm test
"#;
        let findings = analyze_workflow_str(yaml, ".github/workflows/bd.yml");
        let report = RepoReport::new("owner/repo", 1, findings);

        assert_eq!(report.savings_by_category.len(), SAVINGS_CATEGORIES.len());
        assert!(report.estimated_annual_dollars_saved > report.estimated_monthly_dollars_saved);
        assert!(report.estimated_annual_hours_saved > 0.0);
        assert!(report.total_annual_co2_kg_saved > 0.0);

        assert!(report.savings_by_category["caching"].findings_count >= 1);
        assert!(report.savings_by_category["triggers"].findings_count >= 1);
        assert!(report.savings_by_category["concurrency"].findings_count >= 1);
        assert!(report.savings_by_category["runner_os"].findings_count >= 1);
        assert!(report.savings_by_category["timeout"].findings_count >= 1);
        assert!(report.savings_by_category["security"].findings_count >= 1);
        assert_eq!(report.savings_by_category["matrix"].findings_count, 0);
    }

    #[test]
    fn detects_unpinned_and_stale_actions() {
        let yaml = r#"
name: PinningTest
on:
  push:
    paths-ignore: ['**.md']
concurrency:
  group: ${{ github.workflow }}-${{ github.ref }}
  cancel-in-progress: true
jobs:
  check:
    runs-on: ubuntu-latest
    timeout-minutes: 15
    steps:
      - uses: actions/checkout@v2
      - uses: actions/setup-node@v2
        with:
          node-version: '20'
          cache: 'npm'
      - uses: some-org/custom-action@v3
      - uses: third-party/tool@main
      - uses: some-org/pinned-action@0123456789abcdef0123456789abcdef01234567
      - uses: actions/checkout@v4
      - uses: ./.github/actions/local
"#;
        let findings = analyze_workflow_str(yaml, ".github/workflows/actions.yml");
        let unpinned: Vec<&Finding> = findings
            .iter()
            .filter(|f| f.rule_id == RuleId::UnpinnedAction)
            .collect();
        assert_eq!(
            unpinned.len(),
            4,
            "Expected 4 unpinned/stale findings, got: {unpinned:?}"
        );
        let titles: Vec<&str> = unpinned.iter().map(|f| f.title.as_str()).collect();
        let joined = titles.join(" | ");
        assert!(joined.contains("actions/checkout@v2"));
        assert!(joined.contains("actions/setup-node@v2"));
        assert!(joined.contains("some-org/custom-action@v3"));
        assert!(joined.contains("third-party/tool@main"));
        assert!(!joined.contains("pinned-action"));
        assert!(!joined.contains("actions/checkout@v4"));
        assert!(!joined.contains("./.github/actions/local"));
    }

    #[test]
    fn concurrency_preserves_custom_group_and_handles_expressions() {
        let expr_yaml = r#"
name: Expr
on:
  push:
    paths-ignore: ['**.md']
concurrency:
  group: custom-${{ github.ref }}
  cancel-in-progress: ${{ !github.event.pull_request.draft }}
jobs:
  ci:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - run: echo ok
"#;
        assert!(analyze_workflow_str(expr_yaml, ".github/workflows/expr.yml").is_empty());

        let no_cancel_yaml = r#"
name: CustomGroup
on:
  push:
    paths-ignore: ['**.md']
concurrency:
  group: my-custom-group
jobs:
  ci:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - run: echo ok
"#;
        let (optimized, changes) = optimize_workflow_str(no_cancel_yaml);
        assert_eq!(changes.len(), 1);
        assert!(optimized.contains("my-custom-group"));
        assert!(optimized.contains("cancel-in-progress: true"));
    }

    #[test]
    fn optimizer_handles_null_with_mapping() {
        let yaml = r#"
name: NullWith
on:
  push:
    paths-ignore: ['**.md']
concurrency:
  group: g
  cancel-in-progress: true
jobs:
  build:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: actions/setup-python@v5
        with:
      - uses: docker/build-push-action@v5
        with:
"#;
        let (optimized, changes) = optimize_workflow_str(yaml);
        assert_eq!(changes.len(), 2);
        assert!(optimized.contains("cache: pip"));
        assert!(optimized.contains("cache-from: type=gha"));
    }

    #[test]
    fn windows_signals_does_not_false_match_chocolate() {
        let yaml = r#"
name: WinCheck
on:
  push:
    paths-ignore: ['**.md']
concurrency:
  group: g
  cancel-in-progress: true
jobs:
  build:
    runs-on: windows-latest
    timeout-minutes: 10
    steps:
      - name: Print chocolate
        run: echo chocolate
"#;
        let findings = analyze_workflow_str(yaml, ".github/workflows/win.yml");
        assert!(
            findings
                .iter()
                .any(|f| f.rule_id == RuleId::ExpensiveRunnerOs),
            "expected 'chocolate' not to match 'choco ' signal"
        );
    }

    #[test]
    fn windows_signals_match_choco_exe_and_chocolatey_action() {
        let yaml = r#"
name: WinChoco
on:
  push:
    paths-ignore: ['**.md']
concurrency:
  group: g
  cancel-in-progress: true
jobs:
  exe:
    runs-on: windows-latest
    timeout-minutes: 10
    steps:
      - run: choco.exe install foo
  action:
    runs-on: windows-latest
    timeout-minutes: 10
    steps:
      - uses: crazy-max/ghaction-chocolatey@v3
"#;
        let findings = analyze_workflow_str(yaml, ".github/workflows/win.yml");
        assert!(
            !findings
                .iter()
                .any(|f| f.rule_id == RuleId::ExpensiveRunnerOs),
            "expected choco.exe / ghaction-chocolatey to justify the Windows runner"
        );
    }
}
