//! The desktop shell: one window, the match process behind it, and nothing about the game itself.

mod python;
mod worker;

use std::fs::{self, File};
use std::process::exit;
use std::sync::Mutex;
use std::thread;
use std::time::Duration;

use serde_json::{json, Value};
use tauri::{AppHandle, Manager, State, WindowEvent};
use worker::Worker;

const TOKEN_PAGE: &str = "https://github.com/settings/personal-access-tokens/new";

struct Shell {
    smoke: bool,
    lock: Mutex<Option<File>>,
    release: Mutex<Option<String>>,
}

/// Everything the first screen needs. Also takes the lock that keeps a folder to one running app.
#[tauri::command(async)]
fn init(shell: State<Shell>) -> Result<Value, String> {
    let root = python::root()?;
    for folder in ["config", "logs"] {
        fs::create_dir_all(root.join(folder)).map_err(|e| format!("无法写入 {}：{e}", root.display()))?;
    }
    let mut lock = shell.lock.lock().unwrap();
    if lock.is_none() {
        let file = File::options()
            .append(true)
            .create(true)
            .open(root.join("config/launcher.lock"))
            .map_err(|e| e.to_string())?;
        file.try_lock().map_err(|_| "这个文件夹里的 ArkHarness 已经打开了。")?;
        *lock = Some(file);
    }
    python::query(&["options"], None)
}

#[tauri::command(async)]
fn saved(model: String) -> Result<Value, String> {
    python::query(&["saved", &model], None)
}

#[tauri::command(async)]
fn check_update(shell: State<Shell>, token: Option<String>) -> Result<Value, String> {
    let release = python::query(&["update"], Some(json!({ "token": token })))?;
    *shell.release.lock().unwrap() = release["url"].as_str().map(str::to_owned);
    Ok(release)
}

#[tauri::command]
fn start(app: AppHandle, worker: State<Worker>, flag: String, selection: Value) -> Result<(), String> {
    worker.start(app, &flag, &selection)
}

#[tauri::command]
fn stop(app: AppHandle, worker: State<Worker>) {
    worker.stop(&app);
}

/// The page names a destination; it never supplies a path or an address.
#[tauri::command]
fn open(shell: State<Shell>, what: String) -> Result<(), String> {
    let target = match what.as_str() {
        "logs" => python::root()?.join("logs").into_os_string(),
        "token" => TOKEN_PAGE.into(),
        "release" => shell.release.lock().unwrap().clone().ok_or("请先检查更新。")?.into(),
        _ => return Err(format!("未知目标：{what}")),
    };
    open::that_detached(target).map_err(|e| e.to_string())
}

/// The page has drawn its first screen, or shows why it cannot.
#[tauri::command]
fn ready(shell: State<Shell>, error: Option<String>) {
    if let Some(error) = &error {
        eprintln!("{error}");
    }
    if shell.smoke {
        exit(error.is_some().into());
    }
}

pub fn run() -> i32 {
    let smoke = std::env::args().any(|a| a == "--smoke");
    let result = tauri::Builder::default()
        .manage(Shell { smoke, lock: Mutex::default(), release: Mutex::default() })
        .manage(Worker::default())
        .setup(move |app| {
            if smoke {
                // The first start of a new copy is slow: macOS scans every library before it loads.
                thread::spawn(|| {
                    thread::sleep(Duration::from_secs(150));
                    eprintln!("The page did not load");
                    exit(1);
                });
            } else if let Some(window) = app.get_webview_window("main") {
                window.show()?;
            }
            Ok(())
        })
        .on_window_event(|window, event| {
            // Keep the window until the match has stopped. Closing it again forces the stop.
            if let WindowEvent::CloseRequested { api, .. } = event {
                if window.state::<Worker>().close(window.app_handle()) {
                    api.prevent_close();
                }
            }
        })
        .invoke_handler(tauri::generate_handler![init, saved, check_update, start, stop, open, ready])
        .run(tauri::generate_context!());
    match result {
        Ok(()) => 0,
        Err(error) => {
            eprintln!("{error}");
            1
        }
    }
}

/// Entry point for the macOS bundle, whose small main program loads this library.
#[unsafe(no_mangle)]
pub extern "C" fn arkharness_main() -> i32 {
    run()
}
