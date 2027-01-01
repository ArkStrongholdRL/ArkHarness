//! The match process: at most one, started from the page and stopped after its current action.

use std::collections::VecDeque;
use std::io::{BufRead, BufReader, Read, Write};
use std::process::{Child, ChildStdin};
use std::sync::mpsc::channel;
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde_json::{json, Value};
use tauri::{AppHandle, Emitter, Manager};

use crate::python::{self, DRAIN};

const PROBE_TIMEOUT: Duration = Duration::from_secs(60);

#[derive(Default)]
pub struct Worker(Mutex<Option<Match>>);

struct Match {
    child: Arc<Mutex<Child>>,
    stdin: ChildStdin,
    probing: bool,
    stopping: bool,
    timed_out: bool,
    closing: bool,
}

impl Match {
    fn kill(&self) {
        let _ = self.child.lock().unwrap().kill();
    }
}

fn state(app: &AppHandle, running: bool, probing: bool, stopping: bool, status: &str, error: Option<String>) {
    let _ = app.emit(
        "match",
        json!({ "kind": "state", "running": running, "probing": probing, "stopping": stopping,
                "status": status, "error": error }),
    );
}

impl Worker {
    fn idle(&self) -> Result<std::sync::MutexGuard<'_, Option<Match>>, String> {
        let slot = self.0.try_lock().map_err(|_| "正在管理组件，请稍后再试。")?;
        if slot.is_some() {
            return Err("请等当前任务结束后再操作。".into());
        }
        Ok(slot)
    }

    pub fn restart(&self) -> Result<(), String> {
        let _slot = self.idle()?;
        if !python::root()?.join("update/pending/version.json").is_file() {
            return Err("请重新检查更新。".into());
        }
        std::process::exit(75) // tools.bootstrap applies the staged version and relaunches us.
    }

    pub fn components(&self, app: &AppHandle, args: &[&str]) -> Result<Value, String> {
        let _slot = self.idle()?;
        python::components(app, args)
    }

    pub fn start(&self, app: AppHandle, flag: &str, selection: &Value) -> Result<(), String> {
        let (probing, status) = match flag {
            "--probe" => (true, "正在检查连接"),
            "--observe" => (false, "观战中"),
            "--new" | "--resume" | "--attach" => (false, "对局中"),
            _ => return Err(format!("未知操作：{flag}")),
        };
        let mut slot = self.0.try_lock().map_err(|_| "正在管理组件，请稍后再试。")?;
        if slot.is_some() {
            return Ok(());
        }
        let report = matches!(flag, "--new" | "--resume" | "--attach").then(|| {
            json!({
                "since": SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs_f64(),
                "alliance": selection["alliance"].as_str().unwrap_or_default(),
            })
        });
        let mut child = python::command(&["run", flag])?.spawn().map_err(|e| format!("无法启动 Python：{e}"))?;
        let mut stdin = child.stdin.take().unwrap();
        writeln!(stdin, "{selection}").map_err(|e| e.to_string())?;
        let (stdout, stderr) = (child.stdout.take().unwrap(), child.stderr.take().unwrap());
        let child = Arc::new(Mutex::new(child));
        *slot = Some(Match { child: child.clone(), stdin, probing, stopping: false, timed_out: false, closing: false });
        drop(slot);
        state(&app, true, probing, false, status, None);
        if probing {
            let (app, child) = (app.clone(), child.clone());
            thread::spawn(move || {
                thread::sleep(PROBE_TIMEOUT);
                if let Some(m) = app.state::<Worker>().0.lock().unwrap().as_mut() {
                    if Arc::ptr_eq(&m.child, &child) {
                        m.timed_out = true;
                        m.kill();
                    }
                }
            });
        }
        thread::spawn(move || follow(app, child, stdout, stderr, report));
        Ok(())
    }

    /// Asks the match to stop. A second call, or stopping a connection check, ends it at once.
    pub fn stop(&self, app: &AppHandle) {
        if let Some(m) = self.0.lock().unwrap().as_mut() {
            if m.probing || m.stopping || writeln!(m.stdin, "stop").is_err() {
                m.kill();
            }
            m.stopping = true;
            state(app, true, m.probing, true, "正在停止", None);
        }
    }

    /// Whether the window has to stay open because a match is still stopping.
    pub fn close(&self, app: &AppHandle) -> bool {
        let Ok(mut slot) = self.0.try_lock() else { return true };
        match slot.as_mut() {
            Some(m) => m.closing = true,
            None => return false,
        }
        drop(slot);
        self.stop(app);
        true
    }
}

fn follow(
    app: AppHandle,
    child: Arc<Mutex<Child>>,
    stdout: impl Read + Send + 'static,
    mut stderr: impl Read + Send + 'static,
    report: Option<Value>,
) {
    // Only failures before the event stream is up reach stderr.
    let (early_sender, early) = channel();
    thread::spawn(move || {
        let mut text = Vec::new();
        let _ = stderr.read_to_end(&mut text);
        let _ = early_sender.send(String::from_utf8_lossy(&text).into_owned());
    });
    // The last error line, and what the process itself says about how it ended.
    let reason = Arc::new(Mutex::new(None));
    let verdict = Arc::new(Mutex::new(Value::Null));
    let console = Arc::new(Mutex::new(VecDeque::new()));
    let (finished, end) = channel::<()>();
    {
        let report_lines = report.is_some();
        let console = console.clone();
        let (app, reason, verdict) = (app.clone(), reason.clone(), verdict.clone());
        thread::spawn(move || {
            let _finished = finished; // Dropped at the end of the stream.
            for line in BufReader::new(stdout).split(b'\n').map_while(Result::ok) {
                let Ok(event) = serde_json::from_slice::<Value>(&line) else { continue };
                if event["kind"] == "end" {
                    *verdict.lock().unwrap() = event;
                    continue;
                }
                if report_lines && event["kind"] == "line" {
                    let mut lines = console.lock().unwrap();
                    if lines.len() == 450 {
                        lines.pop_front();
                    }
                    let time = event["time"].as_str().unwrap_or_default();
                    let text = event["text"].as_str().unwrap_or_default();
                    lines.push_back(format!("{time}  {text}"));
                }
                if event["tag"] == "error" {
                    *reason.lock().unwrap() = event["text"].as_str().map(|t| {
                        t.trim_start_matches("STOP:").trim_start_matches("harness startup:").trim().to_owned()
                    });
                }
                let _ = app.emit("match", event);
            }
        });
    }
    // Poll: holding the lock for the whole wait would keep a forced stop from reaching the process.
    let code = loop {
        match child.lock().unwrap().try_wait() {
            Ok(Some(status)) => break status.code(),
            Ok(None) => {}
            Err(_) => break None,
        }
        thread::sleep(Duration::from_millis(50));
    };
    let _ = end.recv_timeout(DRAIN);
    let early = early.recv_timeout(DRAIN).unwrap_or_default();
    let reason = reason.lock().unwrap().take();
    let verdict = verdict.lock().unwrap().take();
    let worker = app.state::<Worker>();
    let slot = worker.0.lock().unwrap();
    let Some(m) = slot.as_ref() else { return };
    let (status, error) = if let Some(error) = verdict["error"].as_str() {
        (if m.probing { "连接失败" } else { "对局停下了" }, Some(error.to_owned()))
    } else if m.timed_out {
        ("连接失败", Some("一分钟内没有连上游戏。".to_owned()))
    } else if m.stopping {
        ("已停止", None)
    } else if code == Some(0) {
        (if m.probing { verdict["status"].as_str().unwrap_or("连接成功") } else { "对局已结束" }, None)
    } else {
        let fallback = || early.trim().lines().last().unwrap_or("程序异常退出，详情见日志。").to_owned();
        (if m.probing { "连接失败" } else { "对局停下了" }, Some(reason.unwrap_or_else(fallback)))
    };
    // Keep this run in the slot until its files have been collected. Never hold the mutex across Python.
    let failed = error.is_some() && !m.stopping && !m.closing && code != Some(4); // F12 exits with 4.
    drop(slot);
    let mut result = Value::Null;
    if let Some(mut input) = report.filter(|_| failed) {
        let lines = console.lock().unwrap().drain(..).collect::<Vec<_>>().join("\n");
        input["console"] = json!(format!("{lines}\n{}", error.as_deref().unwrap_or_default()));
        result = python::query(&["report"], Some(input)).unwrap_or_else(|e| json!({"error": e}));
    }
    let mut slot = worker.0.lock().unwrap();
    if slot.take().is_some_and(|m| m.closing) {
        drop(slot);
        return app.exit(0);
    }
    if !result.is_null() {
        *app.state::<crate::Shell>().report.lock().unwrap() = result.clone();
        let _ = app.emit("match", json!({
            "kind": "report", "name": result["name"], "group": result["group"], "error": result["error"]
        }));
    }
    state(&app, false, false, false, status, error);
}
