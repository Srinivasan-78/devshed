use clap::{Parser, Subcommand};
use doc2md_rs::{
    build_llms_full_txt, build_llms_txt, compact_markdown, csv_to_markdown, html_to_markdown,
    DocEntry,
};
use std::fs;
use std::io::{self, Read, Write};
use std::path::PathBuf;
use std::process;

#[derive(Parser)]
#[command(
    name = "doc2md-rs",
    about = "Fast Markdown compaction, CSV/HTML conversion, and llms.txt generation"
)]
struct Cli {
    #[command(subcommand)]
    command: Commands,
}

#[derive(Subcommand)]
enum Commands {
    /// Compact Markdown by collapsing blank lines and trailing spaces outside code fences
    Compact {
        /// Input file path (reads stdin if omitted)
        #[arg(short, long)]
        input: Option<PathBuf>,
        /// Output file path (writes stdout if omitted)
        #[arg(short, long)]
        output: Option<PathBuf>,
    },
    /// Convert CSV text into a Markdown table
    Csv {
        /// Input CSV file path (reads stdin if omitted)
        #[arg(short, long)]
        input: Option<PathBuf>,
        /// Output Markdown file path (writes stdout if omitted)
        #[arg(short, long)]
        output: Option<PathBuf>,
        /// Optional section heading title above the table
        #[arg(short, long, default_value = "")]
        title: String,
    },
    /// Convert lightweight HTML into Markdown
    Html {
        /// Input HTML file path (reads stdin if omitted)
        #[arg(short, long)]
        input: Option<PathBuf>,
        /// Output Markdown file path (writes stdout if omitted)
        #[arg(short, long)]
        output: Option<PathBuf>,
    },
    /// Generate llms.txt or llms-full.txt from a JSON array of DocEntry objects
    LlmsTxt {
        /// Input JSON file path (reads stdin if omitted)
        #[arg(short, long)]
        input: Option<PathBuf>,
        /// Output file path (writes stdout if omitted)
        #[arg(short, long)]
        output: Option<PathBuf>,
        /// Emit concatenated llms-full.txt instead of the llms.txt index
        #[arg(long)]
        full: bool,
        /// Optional token budget for --full truncation
        #[arg(long)]
        token_budget: Option<usize>,
    },
}

fn read_input(path: Option<&PathBuf>) -> io::Result<String> {
    match path {
        Some(p) => fs::read_to_string(p),
        None => {
            let mut buf = String::new();
            io::stdin().read_to_string(&mut buf)?;
            Ok(buf)
        }
    }
}

fn write_output(path: Option<&PathBuf>, content: &str) -> io::Result<()> {
    match path {
        Some(p) => fs::write(p, content),
        None => {
            let mut stdout = io::stdout().lock();
            stdout.write_all(content.as_bytes())?;
            stdout.flush()
        }
    }
}

fn run() -> Result<(), Box<dyn std::error::Error>> {
    let cli = Cli::parse();

    match cli.command {
        Commands::Compact { input, output } => {
            let raw = read_input(input.as_ref())?;
            let result = compact_markdown(&raw);
            write_output(output.as_ref(), &result)?;
        }
        Commands::Csv {
            input,
            output,
            title,
        } => {
            let raw = read_input(input.as_ref())?;
            let result = csv_to_markdown(&raw, &title);
            write_output(output.as_ref(), &result)?;
        }
        Commands::Html { input, output } => {
            let raw = read_input(input.as_ref())?;
            let result = html_to_markdown(&raw);
            write_output(output.as_ref(), &result)?;
        }
        Commands::LlmsTxt {
            input,
            output,
            full,
            token_budget,
        } => {
            let raw = read_input(input.as_ref())?;
            let entries: Vec<DocEntry> = serde_json::from_str(&raw)?;
            let result = if full {
                build_llms_full_txt(&entries, token_budget)
            } else {
                build_llms_txt(&entries)
            };
            write_output(output.as_ref(), &result)?;
        }
    }

    Ok(())
}

fn main() {
    if let Err(err) = run() {
        eprintln!("doc2md-rs error: {err}");
        process::exit(1);
    }
}
