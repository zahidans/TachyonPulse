use std::env;
use std::fs;
use std::process;

use tachyon_diff_compiler::{compile_differential, compile_flamegraph};

fn print_usage() {
    eprintln!(
        "Usage:\n  tachyon-diff-compiler compile <input.folded> [out.json]\n  tachyon-diff-compiler diff <baseline.folded> <target.folded> [out.json]"
    );
}

fn main() {
    let args: Vec<String> = env::args().collect();
    if args.len() < 3 {
        print_usage();
        process::exit(2);
    }

    match args[1].as_str() {
        "compile" => {
            let input_path = &args[2];
            let content = fs::read_to_string(input_path).unwrap_or_else(|e| {
                eprintln!("Failed to read {input_path}: {e}");
                process::exit(1);
            });
            let json = compile_flamegraph(&content).to_json();
            if args.len() >= 4 {
                fs::write(&args[3], json).expect("Failed to write output");
            } else {
                println!("{json}");
            }
        }
        "diff" => {
            if args.len() < 4 {
                print_usage();
                process::exit(2);
            }
            let base_path = &args[2];
            let target_path = &args[3];
            let base = fs::read_to_string(base_path).unwrap_or_else(|e| {
                eprintln!("Failed to read {base_path}: {e}");
                process::exit(1);
            });
            let target = fs::read_to_string(target_path).unwrap_or_else(|e| {
                eprintln!("Failed to read {target_path}: {e}");
                process::exit(1);
            });
            let json = compile_differential(&base, &target).to_json();
            if args.len() >= 5 {
                fs::write(&args[4], json).expect("Failed to write output");
            } else {
                println!("{json}");
            }
        }
        _ => {
            print_usage();
            process::exit(2);
        }
    }
}
