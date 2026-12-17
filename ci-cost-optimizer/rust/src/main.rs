use ci_cost_rs::{
    analyze_repo, analyze_workflow_str, format_json, format_markdown, format_terminal,
    optimize_workflow_str, RepoReport,
};
use clap::{Parser, Subcommand, ValueEnum};
use std::fs;
use std::path::{Path, PathBuf};
use std::process::ExitCode;

#[derive(Parser)]
#[command(
    name = "ci-cost-rs",
    version,
    about = "Analyze and optimize GitHub Actions workflows for CI cost waste"
)]
struct Cli {
    #[command(subcommand)]
    command: Commands,
}

#[derive(Clone, Copy, ValueEnum)]
enum OutputFormat {
    Text,
    Markdown,
    Json,
}

#[derive(Subcommand)]
enum Commands {
    /// Analyze a repository or workflow file for CI cost waste
    Analyze {
        /// Path to repository root or a single workflow YAML file
        path: PathBuf,
        /// Output format
        #[arg(long, value_enum, default_value_t = OutputFormat::Text)]
        format: OutputFormat,
        /// Exit with code 1 if any findings are detected
        #[arg(long)]
        fail_on_findings: bool,
    },
    /// Generate (or apply) safe YAML optimizations for workflows
    Optimize {
        /// Path to repository root or a single workflow YAML file
        path: PathBuf,
        /// Write optimized YAML back to disk
        #[arg(long)]
        apply: bool,
    },
}

fn collect_workflow_files(path: &Path) -> Vec<PathBuf> {
    if path.is_file() {
        return vec![path.to_path_buf()];
    }
    let wf_dir = path.join(".github").join("workflows");
    let dir = if wf_dir.is_dir() { &wf_dir } else { path };
    let mut files: Vec<PathBuf> = fs::read_dir(dir)
        .into_iter()
        .flatten()
        .filter_map(|e| e.ok().map(|entry| entry.path()))
        .filter(|p| {
            p.is_file()
                && matches!(
                    p.extension().and_then(|ext| ext.to_str()),
                    Some("yml" | "yaml")
                )
        })
        .collect();
    files.sort();
    files
}

fn run_analyze(path: &Path, format: OutputFormat, fail_on_findings: bool) -> ExitCode {
    let (scanned, findings) = if path.is_file() {
        match fs::read_to_string(path) {
            Ok(content) => {
                let rel = path.to_string_lossy().replace('\\', "/");
                (1, analyze_workflow_str(&content, &rel))
            }
            Err(err) => {
                eprintln!("Error reading {}: {err}", path.display());
                return ExitCode::from(2);
            }
        }
    } else {
        analyze_repo(path)
    };

    let target = path.to_string_lossy().replace('\\', "/");
    let report = RepoReport::new(target, scanned, findings);

    let output = match format {
        OutputFormat::Text => format_terminal(&report),
        OutputFormat::Markdown => format_markdown(&report),
        OutputFormat::Json => format_json(&report),
    };
    println!("{output}");

    if fail_on_findings && report.total_findings > 0 {
        ExitCode::from(1)
    } else {
        ExitCode::SUCCESS
    }
}

fn run_optimize(path: &Path, apply: bool) -> ExitCode {
    let files = collect_workflow_files(path);
    if files.is_empty() {
        println!("No workflow YAML files found under {}", path.display());
        return ExitCode::SUCCESS;
    }

    let mut total_changes = 0usize;
    for wf in files {
        let Ok(content) = fs::read_to_string(&wf) else {
            eprintln!("Warning: failed to read {}", wf.display());
            continue;
        };
        let (optimized, changes) = optimize_workflow_str(&content);
        if changes.is_empty() {
            continue;
        }
        total_changes += changes.len();
        println!("=== {} ===", wf.display());
        for c in &changes {
            println!("  - {c}");
        }
        if apply {
            if let Err(err) = fs::write(&wf, &optimized) {
                eprintln!("Error writing {}: {err}", wf.display());
                return ExitCode::from(2);
            }
            println!("  [applied]");
        } else {
            println!("\n{optimized}");
        }
    }

    if total_changes == 0 {
        println!("All scanned workflows are already optimized.");
    } else if !apply {
        println!("Re-run with --apply to write changes.");
    }

    ExitCode::SUCCESS
}

fn main() -> ExitCode {
    let cli = Cli::parse();
    match cli.command {
        Commands::Analyze {
            path,
            format,
            fail_on_findings,
        } => run_analyze(&path, format, fail_on_findings),
        Commands::Optimize { path, apply } => run_optimize(&path, apply),
    }
}
