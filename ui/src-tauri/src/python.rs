//! Finds the program folder and runs tools/desktop.py in it.

use std::io::{BufRead, BufReader, Read, Write};
use tauri::{AppHandle, Emitter};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::mpsc::{channel, Receiver};
use std::thread;
use std::time::Duration;

use serde_json::Value;

const RUNTIMES: &[&str] = if cfg!(windows) {
    &["runtime/python.exe", ".venv/Scripts/python.exe"]
} else {
    &["runtime/bin/python3.12", ".venv/bin/python"]
};

/// The nearest folder above this program that holds harness/, or the app/ folder beside a macOS bundle.
pub fn root() -> Result<PathBuf, String> {
    // Not canonicalized: on Windows that yields a \\?\ path, which many programs cannot use as a working directory.
    let exe = std::env::current_exe().map_err(|e| e.to_string())?;
    exe.ancestors()
        .flat_map(|dir| [dir.to_path_buf(), dir.join("app")])
        .find(|dir| dir.join("harness/live.py").is_file())
        .ok_or_else(|| "找不到程序文件，请重新解压完整的安装包。".into())
}

pub fn command(args: &[&str]) -> Result<Command, String> {
    module("tools.desktop", args)
}

fn module(name: &str, args: &[&str]) -> Result<Command, String> {
    let root = root()?;
    let python = RUNTIMES
        .iter()
        .map(|name| root.join(name))
        .find(|path| path.is_file())
        .ok_or("找不到 Python。发行包请重新解压，源码请先运行 uv run tools/setup_workspace.py。")?;
    let mut command = Command::new(&python);
    command
        .args(["-B", "-X", "utf8", "-u", "-m", name])
        .args(args)
        .current_dir(&root)
        .env("PATH", search_path(&python))
        .env_remove("ARK_HARNESS_CONFIG")
        .env_remove("PYTHONHOME")
        .env_remove("PYTHONPATH")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    hidden(&mut command);
    Ok(command)
}

/// Keeps Windows from opening a console window for a child process.
pub fn hidden(command: &mut Command) -> &mut Command {
    #[cfg(windows)]
    std::os::windows::process::CommandExt::creation_flags(command, 0x0800_0000); // CREATE_NO_WINDOW
    command
}

fn search_path(python: &Path) -> std::ffi::OsString {
    let inherited = std::env::var_os("PATH").unwrap_or_default();
    let folders = python.parent().map(Path::to_path_buf).into_iter().chain(std::env::split_paths(&inherited));
    std::env::join_paths(folders).unwrap_or(inherited)
}

/// A process started by the child (adb leaves a server behind) can hold the pipe open after the child itself is gone.
/// Readers therefore wait for the end of the stream only this long once the child has exited.
pub const DRAIN: Duration = Duration::from_millis(500);

/// Reads a pipe on its own thread, chunk by chunk.
fn chunks(mut pipe: impl Read + Send + 'static) -> Receiver<Vec<u8>> {
    let (sender, receiver) = channel();
    thread::spawn(move || {
        let mut buffer = [0; 8192];
        while let Ok(n @ 1..) = pipe.read(&mut buffer) {
            if sender.send(buffer[..n].to_vec()).is_err() {
                break;
            }
        }
    });
    receiver
}

fn drain(chunks: Receiver<Vec<u8>>) -> Vec<u8> {
    std::iter::from_fn(|| chunks.recv_timeout(DRAIN).ok()).flatten().collect()
}

/// Runs one short command and returns the JSON it prints.
pub fn query(args: &[&str], input: Option<Value>) -> Result<Value, String> {
    let mut child = command(args)?.spawn().map_err(|e| format!("无法启动 Python：{e}"))?;
    let mut stdin = child.stdin.take().unwrap();
    if let Some(input) = input {
        writeln!(stdin, "{input}").map_err(|e| e.to_string())?;
    }
    drop(stdin);
    let (stdout, stderr) = (chunks(child.stdout.take().unwrap()), chunks(child.stderr.take().unwrap()));
    let status = child.wait().map_err(|e| e.to_string())?;
    if !status.success() {
        let error = drain(stderr);
        let error = String::from_utf8_lossy(&error);
        return Err(error.trim().lines().last().unwrap_or("Python 异常退出").to_owned());
    }
    serde_json::from_slice(&drain(stdout)).map_err(|e| e.to_string())
}

/// Component setup can run before the desktop module's dependencies are installed.
pub fn components(app: &AppHandle, args: &[&str]) -> Result<Value, String> {
    let mut child = module("tools.components", args)?.spawn().map_err(|e| e.to_string())?;
    let stderr = chunks(child.stderr.take().unwrap());
    let mut result = None;
    for line in BufReader::new(child.stdout.take().unwrap()).lines() {
        let line = line.map_err(|e| e.to_string())?;
        let event: Value = serde_json::from_str(&line).map_err(|e| e.to_string())?;
        if let Some(message) = event["progress"].as_str() {
            let _ = app.emit("match", serde_json::json!({"kind": "progress", "message": message, "percent": event["percent"]}));
        } else {
            result = Some(event);
        }
    }
    if !child.wait().map_err(|e| e.to_string())?.success() {
        let error = drain(stderr);
        return Err(String::from_utf8_lossy(&error).trim().lines().last().unwrap_or("组件安装失败").into());
    }
    result.ok_or("组件操作没有返回结果".into())
}
