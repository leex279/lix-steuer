//! The window of the assistant. It knows nothing about folders, models or Docker: it asks `steuer programm` and shows
//! the answers. Later the same window shows the start page.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::env;
use std::ffi::OsString;
use std::io::{BufRead, BufReader, Read, Write};
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use serde_json::{Map, Value};
use tauri::ipc::Channel;
use tauri::webview::NewWindowResponse;
use tauri::{AppHandle, Manager, Theme, Url, UserAttentionType, WebviewUrl, WebviewWindow, WebviewWindowBuilder};
use tauri_plugin_dialog::DialogExt;

const AGAIN: &str = "--neu"; // the start page asks like this for another setup, see post_open in startpage.py
const OWN_PAGE: &str = "http://tauri.localhost/index.html?neu";
const NO_WINDOW: u32 = 0x0800_0000; // CREATE_NO_WINDOW, the children use the same hidden console
const THIS_PC: &str = "127.0.0.1";

/// Windows gives long paths a prefix that uv, Docker and Compose do not understand.
fn plain(path: &Path) -> PathBuf {
    let text = path.to_string_lossy();
    PathBuf::from(text.strip_prefix(r"\\?\").unwrap_or(&text))
}

/// The folder of the installation. It holds this program, uv and the folder `app` with everything else.
fn home(app: &AppHandle) -> Result<PathBuf, String> {
    app.path().resource_dir().map(|path| plain(&path)).map_err(|e| e.to_string())
}

fn assistant(app: &AppHandle, what: &str) -> Result<Command, String> {
    let home = home(app)?;
    let mut command = if let Some(stand_in) = stand_in() {
        let mut command = Command::new("node");
        command.arg(stand_in);
        command
    } else {
        let mut command = Command::new(home.join("uv.exe"));
        command.args(["run", "--quiet", "--frozen", "--no-dev", "steuer", "programm"]).current_dir(home.join("app"));
        command
    };
    let mut path = OsString::from(&home); // bootstrap.ps1 looks for uv there
    path.push(";");
    path.push(env::var_os("PATH").unwrap_or_default());
    let program = env::current_exe().map_err(|e| e.to_string())?;
    command.arg(what).env("PATH", path).env("STEUER_PROGRAMM", plain(&program)); // also gives the name
    command.env("PYTHONUTF8", "1").env("PYTHONUNBUFFERED", "1");
    let logo = home.join("logo.png");
    if logo.is_file() {
        command.env("STEUER_LOGO", logo);
    }
    command.stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped()).creation_flags(NO_WINDOW);
    Ok(command)
}

/// Tests of the window play the answers of the assistant. The program that people get has no such way in.
fn stand_in() -> Option<OsString> {
    if cfg!(debug_assertions) { env::var_os("STEUER_STAND_IN") } else { None }
}

/// Run one command of the assistant and pass on every line. An address opens in this window and goes nowhere else,
/// because it contains the key of the start page.
#[tauri::command]
async fn assistant_run(
    window: WebviewWindow,
    what: String,
    choices: Map<String, Value>,
    events: Channel<Value>,
) -> Result<(), String> {
    let work = move || {
        let mut child = assistant(window.app_handle(), &what)?.spawn().map_err(|e| e.to_string())?;
        let mut input = child.stdin.take().expect("piped");
        let mut errors = child.stderr.take().expect("piped");
        let output = child.stdout.take().expect("piped");
        input.write_all(Value::Object(choices).to_string().as_bytes()).map_err(|e| e.to_string())?;
        drop(input); // the assistant reads to the end
        let messages = std::thread::spawn(move || {
            let mut bytes = Vec::new();
            let _ = errors.read_to_end(&mut bytes);
            String::from_utf8_lossy(&bytes).trim().to_string()
        });
        let mut answered = false;
        for line in BufReader::new(output).lines().map_while(Result::ok) {
            let Ok(event) = serde_json::from_str::<Value>(&line) else { continue };
            answered = true;
            if event.get("end").is_some() {
                let _ = window.request_user_attention(Some(UserAttentionType::Informational));
            }
            match event["address"].as_str() {
                Some(address) => show(&window, address)?,
                None => drop(events.send(event)), // the page is gone when the start page is shown
            }
        }
        let status = child.wait().map_err(|e| e.to_string())?;
        let messages = messages.join().unwrap_or_default();
        // Without one line of JSON Python did not even start, for example without internet on the first day.
        if answered || status.success() { Ok(()) } else { Err(last_line(&messages)) }
    };
    tauri::async_runtime::spawn_blocking(work).await.map_err(|e| e.to_string())?
}

fn last_line(text: &str) -> String {
    text.lines().last().unwrap_or_default().trim().to_string()
}

fn show(window: &WebviewWindow, address: &str) -> Result<(), String> {
    let url = Url::parse(address).map_err(|e| e.to_string())?;
    if url.scheme() != "http" || url.host_str() != Some(THIS_PC) {
        return Err("Diese Adresse liegt nicht auf diesem PC.".into());
    }
    window.navigate(url).map_err(|e| e.to_string())
}

#[tauri::command]
async fn choose_folder(app: AppHandle, window: WebviewWindow, title: String) -> Option<String> {
    let dialog = app.dialog().file().set_parent(&window).set_title(title);
    let chosen = tauri::async_runtime::spawn_blocking(move || dialog.blocking_pick_folder()).await.ok()??;
    Some(plain(&chosen.into_path().ok()?).to_string_lossy().into())
}

/// What may be shown in this window: the page inside the program, the start page, and documents the start page loads.
fn belongs_here(url: &Url) -> bool {
    matches!(url.scheme(), "about" | "blob" | "tauri") || matches!(url.host_str(), Some(THIS_PC | "tauri.localhost"))
}

/// Links that open a new window: chat and archive on this PC, and pages of the makers of the programs.
fn for_the_browser(url: &Url) -> bool {
    url.scheme() == "https" || (url.scheme() == "http" && matches!(url.host_str(), Some(THIS_PC | "localhost")))
}

fn open_in_browser(url: &Url) {
    if for_the_browser(url) {
        let _ = Command::new("rundll32").arg("url.dll,FileProtocolHandler").arg(url.as_str()).spawn();
    }
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, arguments, _| {
            if let Some(window) = app.get_webview_window("main") {
                if arguments.iter().any(|argument| argument == AGAIN) {
                    let _ = Url::parse(OWN_PAGE).map(|url| window.navigate(url));
                }
                let _ = window.unminimize();
                let _ = window.set_focus();
            }
        }))
        .plugin(tauri_plugin_dialog::init())
        .invoke_handler(tauri::generate_handler![assistant_run, choose_folder])
        .setup(|app| {
            let page = if env::args().any(|argument| argument == AGAIN) { "index.html?neu" } else { "index.html" };
            let title = app.config().app.windows.first().map_or(&app.package_info().name, |window| &window.title);
            WebviewWindowBuilder::new(app, "main", WebviewUrl::App(page.into()))
                .title(title)
                .theme(Some(Theme::Light)) // the page is always light, so its frame is too
                .inner_size(1320.0, 840.0)
                .prevent_overflow() // many laptops have only 1280 x 720
                .min_inner_size(560.0, 520.0)
                .center()
                .visible(stand_in().is_none())
                .disable_drag_drop_handler() // the start page itself takes dropped files
                .on_navigation(belongs_here)
                .on_new_window(|url, _| {
                    open_in_browser(&url);
                    NewWindowResponse::Deny
                })
                .build()?;
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("the window");
}

#[cfg(test)]
mod tests {
    use super::*;

    fn url(text: &str) -> Url {
        Url::parse(text).unwrap()
    }

    #[test]
    fn the_long_prefix_of_windows_is_removed() {
        assert_eq!(plain(Path::new(r"\\?\C:\Programme ü\app")), Path::new(r"C:\Programme ü\app"));
        assert_eq!(plain(Path::new(r"D:\Programme")), Path::new(r"D:\Programme"));
    }

    #[test]
    fn the_window_shows_only_pages_of_this_pc() {
        for good in ["http://127.0.0.1:8020/#start", "http://tauri.localhost/", "blob:http://127.0.0.1:8020/1"] {
            assert!(belongs_here(&url(good)), "{good}");
        }
        for bad in ["https://example.com/", "http://127.0.0.1.example.com/", "file:///C:/", "http://localhost:8020/"] {
            assert!(!belongs_here(&url(bad)), "{bad}");
        }
    }

    #[test]
    fn the_browser_gets_web_pages_and_nothing_that_starts_a_program() {
        for good in ["http://localhost:8040/", "http://127.0.0.1:8010/documents/1", "https://ollama.com/download"] {
            assert!(for_the_browser(&url(good)), "{good}");
        }
        for bad in ["file:///C:/Windows/System32/calc.exe", "ms-settings:display", "http://example.com/"] {
            assert!(!for_the_browser(&url(bad)), "{bad}");
        }
    }

    #[test]
    fn only_the_last_message_of_uv_is_shown() {
        assert_eq!(last_line("warning: a\nerror: no internet\n"), "error: no internet");
        assert_eq!(last_line(""), "");
    }
}
