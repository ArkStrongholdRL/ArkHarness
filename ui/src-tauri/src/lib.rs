//! The desktop shell: one window, the match process behind it, and nothing about the game itself.

mod python;
mod worker;

use std::fs::{self, File, TryLockError};
use std::io::{ErrorKind, Write};
use std::path::Path;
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
    release: Mutex<Value>,
    report: Mutex<Value>,
}

/// Keeps a folder to one running app. The older launcher takes the same lock.
fn lock_folder() -> Result<File, String> {
    let root = python::root()?;
    for folder in ["config", "logs"] {
        fs::create_dir_all(root.join(folder)).map_err(|e| format!("无法写入 {}：{e}", root.display()))?;
    }
    let path = root.join("config/launcher.lock");
    // Windows refuses to lock a file opened only for appending.
    let file = File::options()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(&path)
        .map_err(|e| format!("无法打开 {}：{e}", path.display()))?;
    match file.try_lock() {
        Ok(()) => Ok(file),
        Err(TryLockError::WouldBlock) => Err("旧版启动器正在使用这个文件夹。请先关闭它，再重新打开。".into()),
        Err(TryLockError::Error(e)) => Err(format!("无法锁定 {}：{e}", path.display())),
    }
}

/// Everything the first screen needs. Also takes the lock that keeps a folder to one running app.
#[tauri::command(async)]
fn init(app: AppHandle, shell: State<Shell>, worker: State<Worker>) -> Result<Value, String> {
    let mut lock = shell.lock.lock().unwrap();
    if lock.is_none() {
        *lock = Some(lock_folder()?);
    }
    drop(lock);
    if python::root()?.join("components.json").is_file() {
        worker.components(&app, &["prepare"])?;
    }
    python::query(&["options"], None)
}

#[tauri::command(async)]
fn devices() -> Result<Value, String> {
    python::query(&["devices"], None)
}

/// Starts this program again as administrator. The PC client runs elevated, and Windows drops input sent to it otherwise.
#[tauri::command(async)]
fn elevate(app: AppHandle, shell: State<Shell>, flag: String, selection: Value) -> Result<(), String> {
    python::query(&["remember", &flag], Some(selection))?; // The new window starts from it.
    let exe = std::env::current_exe().map_err(|e| e.to_string())?;
    *shell.lock.lock().unwrap() = None; // The new window takes over this folder.
    let status = python::hidden(std::process::Command::new("powershell.exe").args([
        "-NoProfile",
        "-Command",
        "Start-Process -Verb RunAs -FilePath $env:ARK_HARNESS_EXE",
    ]))
    .env_remove("ARK_HARNESS_UPDATED")
    .env("ARK_HARNESS_EXE", exe)
    .status()
    .map_err(|e| e.to_string())?;
    if status.success() {
        app.exit(0);
        return Ok(());
    }
    *shell.lock.lock().unwrap() = Some(lock_folder()?);
    Err("没有获得管理员权限，无法控制 PC 客户端。".into())
}

#[tauri::command(async)]
fn saved(model: String, multi: bool) -> Result<Value, String> {
    python::query(&["saved", &model, if multi { "multi" } else { "solo" }], None)
}

#[tauri::command(async)]
fn hints() -> Result<Value, String> {
    python::query(&["hints"], None)
}

#[tauri::command(async)]
fn see(id: String) -> Result<(), String> {
    python::query(&["see", &id], None).map(|_| ())
}

#[tauri::command(async)]
fn check_update(shell: State<Shell>, token: Option<String>, beta: Option<bool>) -> Result<Value, String> {
    let release = python::query(&["update"], Some(json!({ "token": token, "beta": beta })))?;
    *shell.release.lock().unwrap() = release.clone();
    Ok(release)
}

#[tauri::command(async)]
fn components(app: AppHandle, worker: State<Worker>, action: String, key: String) -> Result<Value, String> {
    if !matches!(action.as_str(), "install" | "remove" | "refresh") {
        return Err("未知组件操作".into());
    }
    worker.components(&app, &[&action, &key])
}

#[tauri::command]
fn restart(worker: State<Worker>) -> Result<(), String> {
    worker.restart()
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
        "report" => {
            let report = shell.report.lock().unwrap();
            let file = python::root()?.join("logs/reports").join(report["name"].as_str().ok_or("尚未生成问题包")?);
            #[cfg(windows)]
            return std::process::Command::new("explorer.exe").arg("/select,").arg(file).spawn()
                .map(|_| ()).map_err(|e| e.to_string());
            #[cfg(not(windows))]
            return std::process::Command::new("open").arg("-R").arg(file).spawn()
                .map(|_| ()).map_err(|e| e.to_string());
        }
        "qq" | "issues" => shell.report.lock().unwrap()[what.as_str()].as_str().ok_or("尚未生成问题包")?.into(),
        "token" => TOKEN_PAGE.into(),
        "web" => "https://ark.harco.top".into(),
        "release" | "download" => {
            let key = if what == "release" { "url" } else { "download" };
            let release = shell.release.lock().unwrap();
            release[key].as_str().ok_or("请重新检查更新。")?.into()
        }
        _ => return Err(format!("未知目标：{what}")),
    };
    open::that_detached(target).map_err(|e| e.to_string())
}

/// Tells tools/bootstrap.py that the update works. A mark left behind could undo a good version, and Windows refuses
/// to delete a file while a virus scanner reads it, so try for five seconds.
fn confirm_update(root: &Path) {
    let mark = root.join("update/trial");
    for attempt in 1.. {
        match fs::remove_file(&mark) {
            Err(error) if error.kind() != ErrorKind::NotFound => {
                if attempt == 20 {
                    let text = format!("update works, but {} could not be deleted: {error}", mark.display());
                    eprintln!("{text}");
                    let log = File::options().create(true).append(true).open(root.join("logs/update.log"));
                    let _ = log.and_then(|mut file| writeln!(file, "{text}"));
                    return;
                }
                thread::sleep(Duration::from_millis(250));
            }
            _ => return,
        }
    }
}

/// The page has drawn its first screen, or shows why it cannot.
#[tauri::command(async)]
fn ready(shell: State<Shell>, error: Option<String>) {
    if let Some(error) = &error {
        eprintln!("{error}");
        if std::env::var("ARK_HARNESS_UPDATED").as_deref() == Ok("1") {
            exit(76);
        }
    } else if let Ok(root) = python::root() {
        confirm_update(&root);
    }
    if shell.smoke {
        exit(error.is_some().into());
    }
}

/// Brings the window of the running copy to the front. False when there is none.
#[cfg(windows)]
fn focus_running() -> bool {
    use std::ffi::c_void;
    #[link(name = "user32")]
    unsafe extern "system" {
        fn FindWindowW(class: *const u16, title: *const u16) -> *mut c_void;
        fn ShowWindow(window: *mut c_void, command: i32) -> i32;
        fn SetForegroundWindow(window: *mut c_void) -> i32;
    }
    const SW_RESTORE: i32 = 9;
    // The class from tauri.conf.json. A folder window can carry the same title.
    let class: Vec<u16> = "ArkHarnessWindow\0".encode_utf16().collect();
    // Safety: the class is NUL-terminated, and the window handle is only used when it was found.
    unsafe {
        let window = FindWindowW(class.as_ptr(), std::ptr::null());
        !window.is_null() && {
            ShowWindow(window, SW_RESTORE);
            SetForegroundWindow(window);
            true
        }
    }
}

/// macOS itself brings a running app forward when it is opened again.
#[cfg(not(windows))]
fn focus_running() -> bool {
    false
}

pub fn run() -> i32 {
    let smoke = std::env::args().any(|a| a == "--smoke");
    // Opening the app twice shows the window that is already there. Any other failure is reported by init.
    let lock = lock_folder().ok();
    if lock.is_none() && !smoke && focus_running() {
        return 0;
    }
    let result = tauri::Builder::default()
        .manage(Shell { smoke, lock: Mutex::new(lock), release: Mutex::default(), report: Mutex::default() })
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
        .invoke_handler(tauri::generate_handler![init, devices, elevate, saved, hints, see, check_update, components, restart, start, stop, open, ready])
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
