#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod backend;
mod places;
mod reach;
mod shell;
mod join;
mod model_settings;
#[cfg(target_os = "macos")]
mod microphone_settings;
#[cfg(target_os = "macos")]
mod opencode_handoff;
mod connector;
mod connector_secrets;
mod master_key;
#[cfg(target_os = "linux")]
mod deb_update;
#[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
mod gray_update;
#[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
mod stable_update;
#[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
mod update_progress;

use tauri::{
    menu::{Menu, SubmenuBuilder},
    webview::{DownloadEvent, NewWindowResponse},
    Manager, WebviewUrl, WebviewWindowBuilder,
};

const RELEASES: &str = "https://github.com/DingHappy/VortoOne/releases";
const STABLE: &str = "https://github.com/DingHappy/VortoOne/releases/latest";
#[cfg(target_os = "windows")]
const AI_CONTENT_REPORT_ADDRESS: &str = "service@vortotech.com";

fn is_stable_channel(config: &tauri::utils::config::Config) -> bool {
    config.identifier == "com.vorto.vortoone"
}

fn desktop_menu_name(config: &tauri::utils::config::Config) -> &'static str {
    if is_stable_channel(config) { "工作区" } else { "开发版" }
}

/// Keep these macOS windows alive when they are dismissed.
fn hides_on_close(label: &str) -> bool {
    cfg!(target_os = "macos") && (matches!(label, LIVE | "welcome") || is_model_settings_window(label))
}

fn desktop_window<'a>(
    app: &'a tauri::AppHandle,
    label: &str,
    url: WebviewUrl,
) -> WebviewWindowBuilder<'a, tauri::Wry, tauri::AppHandle> {
    let window = WebviewWindowBuilder::new(app, label, url);
    // WKWebView supports separate persistent stores on macOS 14 and later.
    // Keep a single stable store across this app's windows and releases.
    if cfg!(target_os = "macos") && is_stable_channel(app.config()) {
        return window.data_store_identifier([
            0x05, 0xd6, 0x30, 0x93, 0x9c, 0x2e, 0x4f, 0x95,
            0xb8, 0x08, 0x64, 0xe0, 0x64, 0xb5, 0xdd, 0x17,
        ]);
    }
    window
}

fn computer_download(url: &tauri::Url) -> bool {
    url.query().is_none() && url.fragment().is_none()
        && url.path().strip_prefix("/api/computers/downloads/").is_some_and(|id| {
            id.len() == 32 && id.bytes().all(|byte| byte.is_ascii_digit() || matches!(byte, b'a'..=b'f'))
        })
}
#[derive(Default)]
struct ConnectionGate(std::sync::Mutex<()>, std::sync::Mutex<u64>);

impl ConnectionGate {
    fn intent(&self) -> Result<std::sync::MutexGuard<'_, u64>, String> {
        self.1.lock().map_err(|_| "本机服务状态不可用，请稍后重试。".into())
    }

    fn is_current(&self, generation: u64) -> bool {
        self.intent().is_ok_and(|current| *current == generation)
    }

    fn maintenance(&self) -> Result<std::sync::MutexGuard<'_, ()>, String> {
        self.0.try_lock().map_err(|_| "local-server-busy".into())
    }
}
#[cfg(target_os = "macos")]
#[derive(Default)]
struct LiveFullscreen {
    fullscreen: std::sync::atomic::AtomicBool,
    layout_pending: std::sync::atomic::AtomicBool,
}
/// 主窗口现在打开的服务（scheme://host[:port]）。导航闸据此放行：只在这个服务自己的页面里走，别的交给系统浏览器。
/// 本机服务另记端口，盯授权请求的线程据此知道后端换没换。
#[derive(Clone, Default)]
struct LiveAddress(std::sync::Arc<std::sync::Mutex<(String, u16)>>);

impl LiveAddress {
    fn set(&self, port: u16) { self.set_origin(&backend::origin(port), port); }
    fn set_origin(&self, origin: &str, local_port: u16) {
        if let Ok(mut slot) = self.0.lock() { *slot = (origin.to_string(), local_port); }
    }
    fn replace_if_current(&self, previous: &str, port: u16) -> bool {
        let Ok(mut slot) = self.0.lock() else { return false; };
        if slot.0 != previous { return false; }
        *slot = (backend::origin(port), port);
        true
    }
    fn clear(&self) { self.set_origin("", 0); }
    fn port(&self) -> u16 { self.0.lock().map(|slot| slot.1).unwrap_or(0) }
    fn origin(&self) -> String { self.0.lock().map(|slot| slot.0.clone()).unwrap_or_default() }
    fn allows(&self, url: &tauri::Url) -> bool {
        let current = self.origin();
        !current.is_empty() && url.username().is_empty() && url.password().is_none()
            && places::origin(url.as_str()).is_some_and(|o| o == current)
    }

    #[cfg(target_os = "macos")]
    fn reopen_labels(&self) -> &'static [&'static str] {
        if self.origin().is_empty() { &["welcome"] } else { &[LIVE, "welcome"] }
    }
}

fn packaged_url(url: &tauri::Url) -> bool {
    if url.as_str() == "about:blank" {
        return true;
    }
    url.port().is_none()
        && url.username().is_empty()
        && url.password().is_none()
        && ((url.scheme() == "tauri" && url.host_str() == Some("localhost"))
            || (url.scheme() == "http" && url.host_str() == Some("tauri.localhost")))
}

/// 严格校验打包静态页来源：必须是无端口/无凭据的打包 URL、精确匹配目标路径、且无 query/fragment。
pub(crate) fn packaged_page(url: &tauri::Url, expected_path: &str) -> bool {
    packaged_url(url)
        && url.path().strip_prefix('/') == Some(expected_path.trim_start_matches('/'))
        && url.query().is_none()
        && url.fragment().is_none()
}

#[derive(Debug, PartialEq, Eq)]
enum NewWindowAction {
    OpenExternal,
    NavigateLive,
    Deny,
}

fn is_native_action_path(path: &str) -> bool {
    model_settings_path(path)
        || path == NATIVE_UPDATE_CHECK_PATH
        || path.starts_with("/settings/native-open-codex/")
        || path.starts_with("/settings/native-open-opencode/")
        || path.starts_with("/settings/native-open-opencode-desktop/")
}

fn is_browser_sign_in(target: &tauri::Url, address: &LiveAddress) -> bool {
    address.allows(target)
        && target.path() == BROWSER_SIGN_IN_PATH
        && target.fragment().is_none()
}

fn classify_new_window(target: &tauri::Url, address: &LiveAddress) -> NewWindowAction {
    if is_browser_sign_in(target, address) {
        return NewWindowAction::OpenExternal;
    }
    if address.allows(target) {
        return if is_native_action_path(target.path()) {
            NewWindowAction::Deny
        } else {
            NewWindowAction::NavigateLive
        };
    }
    if matches!(target.scheme(), "https" | "http" | "mailto" | "tel")
        && !target.as_str().chars().any(char::is_control)
    {
        return NewWindowAction::OpenExternal;
    }
    NewWindowAction::Deny
}

fn show(
    app: &tauri::AppHandle,
    label: &str,
    path: &str,
    title: &str,
    width: f64,
    height: f64,
) -> tauri::Result<()> {
    if let Some(window) = app.get_webview_window(label) {
        if is_model_settings_window(label) && hides_on_close(label) {
            if window.is_minimized()? {
                window.unminimize()?;
            } else if !window.is_visible()? {
                window.reload()?;
            }
        }
        window.show()?;
        window.set_focus()?;
        return Ok(());
    }
    let window = desktop_window(app, label, WebviewUrl::App(path.into()));
    let window = match label {
        QUICK_MODEL_SETTINGS_WINDOW => window.initialization_script("window.__vortooneQuickModelSettings = true;"),
        DEEPSEEK_MODEL_SETTINGS_WINDOW => window.initialization_script("window.__vortooneDeepSeekModelSettings = true;"),
        _ => window,
    };
    window
        .title(title)
        .inner_size(width, height)
        .min_inner_size(900.0_f64.min(width), 600.0_f64.min(height))
        .center()
        .on_navigation(packaged_url)
        .on_new_window(|_, _| NewWindowResponse::Deny)
        .build()?;
    Ok(())
}

fn show_versions(app: &tauri::AppHandle) -> tauri::Result<()> {
    if let Some(window) = app.get_webview_window("versions") {
        let _ = window.unminimize();
    }
    show(
        app,
        "versions",
        "versions.html",
        &format!("{} · 版本管理", app.package_info().name),
        900.0,
        660.0,
    )
}

const LIVE: &str = "live";
const MODEL_SETTINGS_WINDOW: &str = "model-settings";
const QUICK_MODEL_SETTINGS_WINDOW: &str = "quick-model-settings";
const DEEPSEEK_MODEL_SETTINGS_WINDOW: &str = "deepseek-model-settings";
const SETUP_MODEL_PATH: &str = "/onboarding/native-model-settings";
const QUICK_SETUP_MODEL_PATH: &str = "/onboarding/native-quick-model-settings";
const DEEPSEEK_SETUP_MODEL_PATH: &str = "/settings/native-configure-deepseek";
const NATIVE_UPDATE_CHECK_PATH: &str = "/settings/native-check-update";
const BROWSER_SIGN_IN_PATH: &str = "/desktop/sign-in";
const SIGNED_IN_PATH: &str = "/desktop/signed-in";

fn show_model_settings(app: &tauri::AppHandle) -> tauri::Result<()> {
    show_model_settings_window(app, MODEL_SETTINGS_WINDOW)
}

fn model_settings_path(path: &str) -> bool {
    matches!(path, SETUP_MODEL_PATH | QUICK_SETUP_MODEL_PATH | DEEPSEEK_SETUP_MODEL_PATH)
}

fn is_model_settings_window(label: &str) -> bool {
    matches!(label, MODEL_SETTINGS_WINDOW | QUICK_MODEL_SETTINGS_WINDOW | DEEPSEEK_MODEL_SETTINGS_WINDOW)
}

fn show_model_settings_window(app: &tauri::AppHandle, label: &'static str) -> tauri::Result<()> {
    let open = move |handle: &tauri::AppHandle| {
        show(handle, label, "model-settings.html", "配置模型", 620.0, 690.0)
    };
    if !hides_on_close(label) {
        return open(app);
    }
    // Serialize the visibility check and reopening on the AppKit thread.
    let handle = app.clone();
    app.run_on_main_thread(move || {
        if let Err(error) = open(&handle) {
            eprintln!("无法打开模型配置窗口: {error}");
        }
    })
}

fn ai_connections_target(mut url: tauri::Url) -> Option<tauri::Url> {
    places::origin(url.as_str())?;
    if let Some(org) = url.path().strip_prefix("/org/").and_then(|path| path.split('/').next())
        .filter(|org| org.len() == 36 && org.bytes().all(|byte| byte.is_ascii_hexdigit() || byte == b'-'))
    {
        let path = format!("/org/{org}/settings/usage");
        url.set_path(&path);
        url.set_query(Some("executors=1"));
    } else {
        url.set_path("/");
        url.set_query(Some("open=ai"));
    }
    url.set_fragment(None);
    Some(url)
}

fn show_ai_connections(app: &tauri::AppHandle) -> tauri::Result<()> {
    if let Some(window) = app.get_webview_window(LIVE) {
        if let Some(target) = ai_connections_target(window.url()?) {
            window.navigate(target)?;
            window.show()?;
            window.set_focus()?;
            return Ok(());
        }
    }
    let _ = shell::open_window(app, "welcome");
    Ok(())
}

#[cfg(target_os = "macos")]
const OPEN_PERSONAL_CODEX_PREFIX: &str = "/settings/native-open-codex/";

#[cfg(target_os = "macos")]
fn personal_codex_thread<'a>(
    source: &'a tauri::Url,
    target: &'a tauri::Url,
    live_origin: &str,
    managed_origin: &str,
) -> Option<(&'a str, &'a str, Option<&'a str>, &'a str)> {
    let (org, page) = source.path().strip_prefix("/org/")?.split_once('/')?;
    if !places::is_loopback(managed_origin)
        || live_origin != managed_origin
        || places::origin(source.as_str()).as_deref() != Some(managed_origin)
        || places::origin(target.as_str()).as_deref() != Some(managed_origin)
        || target.query().is_some()
        || target.fragment().is_some()
    {
        return None;
    }
    let uuid = |value: &str| value.len() == 36
        && value.bytes().enumerate().all(|(index, byte)| match index {
            8 | 13 | 18 | 23 => byte == b'-',
            _ => matches!(byte, b'0'..=b'9' | b'a'..=b'f'),
        });
    if !uuid(org) { return None; }
    let matches_query = |key: &str, value: &str, allows_missing: bool| {
        let mut matches = source.query_pairs().filter(|(name, _)| name.as_ref() == key);
        let matched = matches.next().map_or(allows_missing, |(_, actual)| actual.as_ref() == value);
        matched && matches.next().is_none()
    };
    let mut segments = target.path().strip_prefix(OPEN_PERSONAL_CODEX_PREFIX)?.split('/');
    let first = segments.next()?;
    let Some(session) = segments.next() else {
        // Older web bundles only know the original conversation's handoff route.
        let agent = page.strip_prefix("dm/agent/")?;
        return (uuid(agent) && uuid(first) && matches_query("sessionId", "default", true))
            .then_some((org, agent, None, first));
    };
    let thread = segments.next()?;
    if segments.next().is_some() || !uuid(first) || (session != "default" && !uuid(session)) || !uuid(thread) {
        return None;
    }
    let agent = first;
    let source_allowed = if page == "codex-sessions" {
        matches_query("agentId", agent, true)
    } else {
        page.strip_prefix("dm/agent/") == Some(agent)
            && matches_query("sessionId", session, session == "default")
    };
    source_allowed.then_some((org, agent, Some(session), thread))
}

#[cfg(target_os = "macos")]
fn open_personal_codex(app: &tauri::AppHandle, target: &tauri::Url) {
    let Some(port) = app.state::<backend::Backend>().local_port() else { return; };
    let managed = backend::origin(port);
    let Some(live) = app.get_webview_window(LIVE) else { return; };
    let Ok(source) = live.url() else { return; };
    let Some((org, agent, session, thread)) =
        personal_codex_thread(&source, target, &app.state::<LiveAddress>().origin(), &managed)
    else { return; };
    let Ok(data) = app.path().app_data_dir() else { return; };
    let Ok(token) = std::fs::read_to_string(data.join(places::OWNER_KEY_FILE)) else { return; };
    let token = token.trim();
    if token.len() != 64 || !token.bytes().all(|byte| byte.is_ascii_hexdigit())
        || !backend::ready_codex_thread(port, token, org, agent, session, thread)
    {
        return;
    }
    if let Err(error) = tauri_plugin_opener::open_url(format!("codex://threads/{thread}"), None::<&str>) {
        eprintln!("无法在 Codex 中打开会话: {error}");
    }
}

fn setup_model_navigation(source: &tauri::Url, target: &tauri::Url, live_origin: &str, managed_origin: &str) -> bool {
    let workspace = source.path().strip_prefix("/org/")
        .and_then(|path| path.split_once('/'))
        .filter(|(org, _)| !org.is_empty());
    let workspace_page = workspace
        .is_some_and(|(_, page)| matches!(page, "home" | "settings/usage")
            || page.strip_prefix("dm/agent/").is_some_and(|id| !id.is_empty() && id.bytes().all(|byte|
                byte.is_ascii_hexdigit() || byte == b'-')));
    let permitted_page = match target.path() {
        SETUP_MODEL_PATH | QUICK_SETUP_MODEL_PATH => source.path() == "/onboarding" || workspace_page,
        DEEPSEEK_SETUP_MODEL_PATH => workspace.is_some_and(|(_, page)| page == "settings/usage"),
        _ => false,
    };
    permitted_page
        && target.query().is_none() && target.fragment().is_none()
        && places::is_loopback(managed_origin)
        && live_origin == managed_origin
        && places::origin(source.as_str()).as_deref() == Some(managed_origin)
        && places::origin(target.as_str()).as_deref() == Some(managed_origin)
}

fn open_setup_model_settings(app: &tauri::AppHandle, target: &tauri::Url) {
    let Some(managed) = app.state::<backend::Backend>().local_origin() else { return; };
    let Some(live) = app.get_webview_window(LIVE) else { return; };
    let Ok(source) = live.url() else { return; };
    let Ok(data) = app.path().app_data_dir() else { return; };
    if setup_model_navigation(&source, target, &app.state::<LiveAddress>().origin(), &managed)
        && (source.path() != "/onboarding" || places::desktop_setup_at_model(&data.join("home"))) {
        let label = match target.path() {
            QUICK_SETUP_MODEL_PATH => QUICK_MODEL_SETTINGS_WINDOW,
            DEEPSEEK_SETUP_MODEL_PATH => DEEPSEEK_MODEL_SETTINGS_WINDOW,
            _ => MODEL_SETTINGS_WINDOW,
        };
        if let Err(error) = show_model_settings_window(app, label) {
            eprintln!("无法打开模型配置窗口: {error}");
        }
    }
}

#[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
fn native_update_origin(url: &tauri::Url, live_origin: &str, managed_origin: &str) -> bool {
    places::is_loopback(managed_origin)
        && live_origin == managed_origin
        && places::origin(url.as_str()).as_deref() == Some(managed_origin)
}

#[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
fn native_update_navigation(
    source: &tauri::Url,
    target: &tauri::Url,
    live_origin: &str,
    managed_origin: &str,
) -> bool {
    let workspace_about = source.path().strip_prefix("/org/")
        .and_then(|path| path.split_once('/'))
        .is_some_and(|(org, page)| !org.is_empty() && page == "settings/about");
    workspace_about
        && target.path() == NATIVE_UPDATE_CHECK_PATH
        && target.query().is_none()
        && target.fragment().is_none()
        && native_update_origin(source, live_origin, managed_origin)
        && places::origin(target.as_str()).as_deref() == Some(managed_origin)
}

#[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
fn native_update_origin_for(app: &tauri::AppHandle) -> Option<String> {
    if !is_stable_channel(app.config()) || !stable_update::supported() {
        return None;
    }
    app.state::<backend::Backend>().local_origin()
}

#[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
fn advertise_native_update(window: &tauri::WebviewWindow, page: &tauri::Url) {
    let app = window.app_handle();
    let Some(managed) = native_update_origin_for(app) else { return; };
    if native_update_origin(page, &app.state::<LiveAddress>().origin(), &managed) {
        let Ok(origin_json) = serde_json::to_string(&managed) else { return; };
        // The WebView may navigate again before evaluation reaches the document.
        let _ = window.eval(format!(
            "if (window.location.origin === {origin_json}) {{
                window.__vortooneNativeUpdateCheck = true;
                window.dispatchEvent(new Event('vortoone:native-update-check-availability'));
            }}"
        ));
    }
}

/// Decides whether the active live webview page may receive the local sidecar origin
/// for Personal Tool Aggregation Space (`/api/workbench/*`, `/ws/workbench`, ADR-043).
/// Requires a managed loopback sidecar and a page whose origin matches the active `LiveAddress`.
fn workbench_origin_for_page(page: &tauri::Url, live_origin: &str, managed_origin: &str) -> Option<String> {
    if live_origin.is_empty() || !places::is_loopback(managed_origin) {
        return None;
    }
    let page_origin = places::origin(page.as_str())?;
    if page_origin != live_origin {
        return None;
    }
    Some(managed_origin.to_string())
}

#[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
fn advertise_workbench_origin(window: &tauri::WebviewWindow, page: &tauri::Url) {
    let app = window.app_handle();
    let Some(managed) = app.state::<backend::Backend>().local_origin() else { return; };
    let live_origin = app.state::<LiveAddress>().origin();
    let Some(local_origin) = workbench_origin_for_page(page, &live_origin, &managed) else { return; };
    let Ok(page_origin_json) = serde_json::to_string(&live_origin) else { return; };
    let Ok(local_origin_json) = serde_json::to_string(&local_origin) else { return; };
    // Never advertise secrets or master tokens — only the local loopback sidecar origin.
    let _ = window.eval(format!(
        "if (window.location.origin === {page_origin_json}) {{
            window.__vortooneWorkbench = {{ localOrigin: {local_origin_json}, mode: 'local_sidecar' }};
            window.dispatchEvent(new Event('vortoone:workbench-host-changed'));
        }}"
    ));
}

#[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
fn check_update_from_about(app: &tauri::AppHandle, target: &tauri::Url) {
    let Some(managed) = native_update_origin_for(app) else { return; };
    let Some(live) = app.get_webview_window(LIVE) else { return; };
    let Ok(source) = live.url() else { return; };
    if native_update_navigation(&source, target, &app.state::<LiveAddress>().origin(), &managed) {
        stable_update::check(app.clone(), true);
    }
}

fn live_window_capability(port: u16) -> tauri::ipc::CapabilityBuilder {
    live_window_capability_for(&backend::origin(port), &format!("dev-live-window-{port}"))
}

/// 主窗口里服务自己的页面只能拖动、双击标题栏放大窗口；拿不到任何宿主命令。
fn live_window_capability_for(origin: &str, id: &str) -> tauri::ipc::CapabilityBuilder {
    tauri::ipc::CapabilityBuilder::new(id)
        .local(false)
        .remote(format!("{origin}/*"))
        .webview(LIVE)
        .permission("core:window:allow-start-dragging")
        .permission("core:window:allow-internal-toggle-maximize")
}

/// 优先启动随包后端；源码模式只供未打包运行时的开发环境使用。
/// 在后台线程里跑：后端冷启动要几秒到几十秒，不能卡住界面。
fn connect(app: tauri::AppHandle) {
    start_backend(app, true);
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum BackendStart {
    Workspace,
    Background,
    Resume,
    TimedResume(u64),
}

impl BackendStart {
    fn opens_workspace(self, resume_local_window: bool, local_selected: impl FnOnce() -> bool) -> bool {
        match self {
            Self::Workspace => true,
            Self::Background => false,
            Self::Resume | Self::TimedResume(_) => resume_local_window && local_selected(),
        }
    }
}

fn start_backend(app: tauri::AppHandle, open_workspace: bool) {
    let mode = if open_workspace { BackendStart::Workspace } else { BackendStart::Background };
    spawn_backend_start(app, mode);
}

fn spawn_backend_start(app: tauri::AppHandle, mode: BackendStart) {
    let generation = match app.state::<ConnectionGate>().intent() {
        Ok(current) => *current,
        Err(error) => { eprintln!("连接后端失败: {error}"); return; }
    };
    queue_backend_start(app, mode, generation);
}

fn resume_backend(app: tauri::AppHandle, generation: u64) {
    queue_backend_start(app, BackendStart::Resume, generation);
}

fn queue_backend_start(app: tauri::AppHandle, mode: BackendStart, generation: u64) {
    std::thread::spawn(move || {
        if let Err(error) = start_backend_now(&app, mode, generation) {
            if !app.state::<ConnectionGate>().is_current(generation) { return; }
            eprintln!("连接后端失败: {error}");
            let message = format!("{} · 没有连上后端：{error}", app.package_info().name);
            if let Some(window) = app.get_webview_window("main") {
                let _ = window.set_title(&message);
            }
        }
    });
}

fn resume_backend_now(app: &tauri::AppHandle, generation: u64) -> Result<(), String> {
    start_backend_now(app, BackendStart::Resume, generation)
}

fn start_backend_now(app: &tauri::AppHandle, mode: BackendStart, generation: u64) -> Result<(), String> {
    let gate = app.state::<ConnectionGate>();
    let _guard = gate.0.lock().map_err(|_| "本机服务状态不可用，请稍后重试。")?;
    let config_dir = app.path().app_config_dir().map_err(|e| e.to_string())?;
    let data = app.path().app_data_dir().map_err(|e| e.to_string())?;
    let backend = app.state::<backend::Backend>();
    let resources = app.path().resource_dir().map_err(|e| e.to_string())?;
    let ui = resources.join("web");
    let runtime = resources.join("runtime").join(backend::BUNDLED_RUNTIME);
    let env_file = model_settings::env_file(&config_dir, &data);
    let config = if runtime.is_file() { None } else {
        let Ok(text) = std::fs::read_to_string(config_dir.join(backend::CONFIG_FILE)) else { return Ok(()); };
        let mut config = backend::parse_config(&text)?;
        config.env_file = env_file.clone();
        Some(config)
    };
    let address = app.state::<LiveAddress>();
    let expected_live = address.origin();
    let (resume_local_window, initial_selection) = {
        let intent = gate.intent()?;
        if *intent != generation { return Ok(()); }
        let local = places::read_local(&config_dir, &data);
        if !local.installed && local.erased.is_some() { return Ok(()); }
        if let BackendStart::TimedResume(deadline) = mode {
            if !local.hold_due(deadline, shell::now_ms()) { return Ok(()); }
        } else if local.held || (local.installed && !local.run) {
            return Ok(());
        }
        std::fs::create_dir_all(&data).map_err(|e| e.to_string())?;
        backend.stop();
        shell::record_phase(app, "starting");
        (expected_live.is_empty() || local.owns_server(&expected_live), places::read_servers(&config_dir).current)
    };
    shell::notify_status(app);
    let home = data.join("home");
    let log = data.join("backend.log");
    // 凭据加密的主密钥（docs/CREDENTIAL_ENCRYPTION.md）：macOS 在系统钥匙串，其余在家旁边的钥匙文件。
    let master = master_key::for_local_service(
        &data, connector_secrets::supported_channel(&app.config().identifier).ok());
    let started = backend::owner_key(&data.join(places::OWNER_KEY_FILE)).and_then(|key| {
        let cancelled = || !gate.is_current(generation);
        if let Some(config) = config {
            backend::start(&config, &home, &ui, &log, &key, &master, cancelled)
        } else {
            backend::start_bundled(
                &runtime, env_file.as_deref(), &home, &ui, &log, &key, &master,
                &app.package_info().version.to_string(), cancelled,
            )
        }
    });
    let installed = {
        let intent = gate.intent()?;
        if *intent != generation {
            if let Ok((mut child, ..)) = started {
                let _ = child.kill();
                let _ = child.wait();
            }
            return Ok(());
        }
        let result = started.and_then(|(child, port, token, native)| {
            backend.install(child, native)?;
            let deadline = match mode { BackendStart::TimedResume(deadline) => Some(deadline), _ => None };
            if let Err(error) = shell::local_started(app, port, generation, deadline) {
                backend.stop();
                return Err(error);
            }
            Ok((port, token))
        });
        shell::record_phase(app, if result.is_ok() { "running" } else { "failing" });
        result
    };
    shell::notify_status(app);
    let (port, token) = installed?;
    let local_selected = || places::read_servers(&config_dir).current.as_deref()
        .is_none_or(|current| places::read_local(&config_dir, &data).owns_server(current));
    if !mode.opens_workspace(resume_local_window, local_selected) {
        if gate.is_current(generation) { connector::resume(app.clone()); }
        return Ok(());
    }
    let outcome = (|| {
        let url: tauri::Url = backend::sign_in_url(port, &token)?.parse().map_err(|_| "登录地址无效".to_string())?;
        app.add_capability(live_window_capability(port)).map_err(|e| e.to_string())?;
        {
            let intent = gate.intent()?;
            if *intent != generation || (matches!(mode, BackendStart::Resume | BackendStart::TimedResume(_)) && !local_selected()) {
                return Ok(());
            }
            if mode == BackendStart::Workspace {
                let selected = places::read_servers(&config_dir).current;
                if selected != initial_selection && !selected.as_deref().is_some_and(|server| {
                    places::read_local(&config_dir, &data).owns_server(server)
                }) {
                    return Ok(());
                }
            }
            if !address.replace_if_current(&expected_live, port) { return Ok(()); }
        }
        watch_consents(app.clone(), port, token.clone());
        show_live_for_start(app, url, Some(generation))
    })();
    if outcome.is_ok() || matches!(mode, BackendStart::Resume | BackendStart::TimedResume(_)) {
        if gate.is_current(generation) { connector::resume(app.clone()); }
    } else {
        let intent = gate.intent()?;
        if *intent != generation { return Ok(()); }
        backend.stop();
        shell::record_phase(app, "failing");
        drop(intent);
        shell::notify_status(app);
    }
    outcome
}

#[cfg(target_os = "macos")]
fn darwin_major_version() -> Option<u32> {
    let mut info: libc::utsname = unsafe { std::mem::zeroed() };
    if unsafe { libc::uname(&mut info) } != 0 {
        return None;
    }
    let release = unsafe { std::ffi::CStr::from_ptr(info.release.as_ptr()) }.to_str().ok()?;
    parse_darwin_major(release)
}

#[cfg(any(target_os = "macos", test))]
fn parse_darwin_major(release: &str) -> Option<u32> {
    release.split('.').next()?.parse::<u32>().ok()
}

/// Centers the macOS traffic lights vertically inside the 48pt web `.titlebar` (center = 24pt).
///
/// `tao`'s `inset_traffic_lights(x, y)` sets `title_bar_container_view.height = close.height + y`,
/// so the button center lands at `y + close.height / 2 - close.origin.y`:
/// - macOS 13–15 (Darwin <= 24): `close.frame = (_, 6, 14, 16)` -> `y = 22.0` gives `cy = 24.0pt`.
/// - macOS 26+ (Darwin >= 25): `close.frame = (9, 9, 14, 14)` -> `y = 26.0` gives `cy = 24.0pt`.
#[cfg(any(target_os = "macos", test))]
fn macos_traffic_light_position_for_darwin(darwin_major: Option<u32>) -> (f64, f64) {
    let y = match darwin_major {
        Some(major) if major >= 25 => 26.0,
        _ => 22.0,
    };
    (18.0, y)
}

#[cfg(target_os = "macos")]
fn macos_traffic_light_position() -> tauri::LogicalPosition<f64> {
    let (x, y) = macos_traffic_light_position_for_darwin(darwin_major_version());
    tauri::LogicalPosition::new(x, y)
}

#[cfg(target_os = "macos")]
fn sync_live_fullscreen(window: &tauri::WebviewWindow, force: bool) {
    if window.label() != LIVE {
        return;
    }
    let Ok(fullscreen) = window.is_fullscreen() else { return; };
    let state = window.app_handle().state::<LiveFullscreen>();
    let previous = state.fullscreen.swap(fullscreen, std::sync::atomic::Ordering::Relaxed);
    // AppKit can restore the system inset during layout (notably when the appearance
    // changes) without redrawing TaoView. Tao 0.37 reapplies our configured inset
    // after setTitle: on the main queue. Coalesce bursts and let AppKit finish first.
    if !fullscreen && !state.layout_pending.swap(true, std::sync::atomic::Ordering::Relaxed) {
        let handle = window.app_handle().clone();
        tauri::async_runtime::spawn_blocking(move || {
            std::thread::sleep(std::time::Duration::from_millis(100));
            let state = handle.state::<LiveFullscreen>();
            state.layout_pending.store(false, std::sync::atomic::Ordering::Relaxed);
            if let Some(live) = handle.get_webview_window(LIVE) {
                if matches!(live.is_fullscreen(), Ok(false)) {
                    if let Ok(title) = live.title() {
                        let _ = live.set_title(&title);
                    }
                }
            }
        });
    }
    if force || previous != fullscreen {
        let flag = if fullscreen { "true" } else { "false" };
        let _ = window.eval(format!(
            "document.documentElement?.toggleAttribute('data-fullscreen', {flag});"
        ));
    }
}

fn desktop_titlebar_script() -> String {
    let platform = if cfg!(target_os = "macos") {
        "mac"
    } else {
        std::env::consts::OS
    };
    #[cfg(target_os = "macos")]
    let desktop_opencode = opencode_handoff::desktop_available();
    #[cfg(not(target_os = "macos"))]
    let desktop_opencode = false;
    let script = include_str!("../../desktop-titlebar.js");
    let platform_json = serde_json::to_string(platform).unwrap_or_else(|_| "\"mac\"".into());
    format!("((platform, desktopOpenCode) => {{\n{script}\n}})({platform_json}, {desktop_opencode});")
}

/// 主窗口打开 url（本机服务的交接登录地址，或别处服务的页面）。已开着就原地导航。
fn show_live(app: &tauri::AppHandle, url: tauri::Url) -> Result<(), String> {
    show_live_for_start(app, url, None)
}

fn show_live_for_start(app: &tauri::AppHandle, url: tauri::Url, generation: Option<u64>) -> Result<(), String> {
    let handle = app.clone();
    app.run_on_main_thread(move || {
        if generation.is_some_and(|value| !handle.state::<ConnectionGate>().is_current(value)) {
            return;
        }
        let address = handle.state::<LiveAddress>().inner().clone();
        if !address.allows(&url) {
            return;
        }
        if let Some(window) = handle.get_webview_window(LIVE) {
            // 同名 WebView 销毁后的异步清理会影响刚重建的窗口；重连只导航现有窗口。
            // 导航闸读取当前端口，仍不允许旧服务或其它本机地址进入主窗口。
            if let Err(error) = window.navigate(url) {
                eprintln!("无法重新连接主窗口: {error}");
            }
            let _ = window.unminimize();
            let _ = window.show();
            let _ = window.set_focus();
            return;
        }
        let download_address = address.clone();
        let new_window_address = address.clone();
        let new_window_handle = handle.clone();
        let setup_handle = handle.clone();
        // A cold start can finish restoring the workspace after the OS opened
        // the invitation. Keep its confirmation visible until the user acts.
        let welcome = handle.get_webview_window("welcome").filter(|w| {
            url.query() != Some("desktop_join=1") && handle.get_webview_window("main").is_some()
                && w.is_focused().unwrap_or(false)
        });
        let builder = desktop_window(&handle, LIVE, WebviewUrl::External(url))
            .focused(welcome.is_none())
            .title(&handle.package_info().name)
            .initialization_script(desktop_titlebar_script())
            .inner_size(1440.0, 960.0)
            .min_inner_size(900.0, 600.0)
            .center()
            // 窗口只在后端自己的地址里走；外部链接交给系统浏览器
            .on_navigation(move |target| {
                #[cfg(target_os = "macos")]
                if target.path() == microphone_settings::PATH {
                    if address.allows(target) {
                        let app = setup_handle.clone();
                        let target = target.clone();
                        tauri::async_runtime::spawn_blocking(move || microphone_settings::open(&app, &target));
                    }
                    return false;
                }
                #[cfg(target_os = "macos")]
                if opencode_handoff::is_handoff_path(target.path()) {
                    if address.allows(target) {
                        let app = setup_handle.clone();
                        let target = target.clone();
                        tauri::async_runtime::spawn_blocking(move || opencode_handoff::open(&app, &target));
                    }
                    return false;
                }
                #[cfg(target_os = "macos")]
                if target.path().starts_with(OPEN_PERSONAL_CODEX_PREFIX) {
                    if address.allows(target) {
                        let app = setup_handle.clone();
                        let target = target.clone();
                        tauri::async_runtime::spawn_blocking(move || open_personal_codex(&app, &target));
                    }
                    return false;
                }
                if target.path() == NATIVE_UPDATE_CHECK_PATH {
                    #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
                    if address.allows(target) {
                        // WebView2 must finish the navigation callback before querying the window.
                        let app = setup_handle.clone();
                        let target = target.clone();
                        tauri::async_runtime::spawn_blocking(move || check_update_from_about(&app, &target));
                    }
                    return false;
                }
                if model_settings_path(target.path()) && address.allows(target) {
                    // WebView2 must finish this navigation callback before opening another window.
                    let app = setup_handle.clone();
                    let target = target.clone();
                    tauri::async_runtime::spawn_blocking(move || open_setup_model_settings(&app, &target));
                    return false;
                }
                if is_browser_sign_in(target, &address) {
                    let _ = tauri_plugin_opener::open_url(target.as_str(), None::<&str>);
                    return false;
                }
                if address.allows(target) {
                    if target.path() == SIGNED_IN_PATH {
                        let app = setup_handle.clone();
                        let _ = setup_handle.run_on_main_thread(move || {
                            if let Some(window) = app.get_webview_window(LIVE) {
                                let _ = window.show();
                                let _ = window.unminimize();
                                let _ = window.set_focus();
                            }
                        });
                    }
                    return true;
                }
                if matches!(target.scheme(), "https" | "http") {
                    let _ = tauri_plugin_opener::open_url(target.as_str(), None::<&str>);
                }
                false
            })
            .on_new_window(move |target, _| {
                match classify_new_window(&target, &new_window_address) {
                    NewWindowAction::OpenExternal => {
                        let _ = tauri_plugin_opener::open_url(target.as_str(), None::<&str>);
                    }
                    NewWindowAction::NavigateLive => {
                        let app = new_window_handle.clone();
                        let _ = new_window_handle.run_on_main_thread(move || {
                            if let Some(window) = app.get_webview_window(LIVE) {
                                let _ = window.navigate(target);
                            }
                        });
                    }
                    NewWindowAction::Deny => {}
                }
                NewWindowResponse::Deny
            })
            .on_download(move |window, event| match event {
                DownloadEvent::Requested { url, destination } => {
                    download_address.allows(&url) && computer_download(&url)
                        && window.app_handle().path().download_dir().ok()
                            .is_some_and(|directory| destination.parent() == Some(directory.as_path()))
                        && !destination.exists()
                }
                _ => true,
            });
        #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
        let builder = builder.on_page_load(|window, payload| {
            if matches!(payload.event(), tauri::webview::PageLoadEvent::Finished) {
                join::deliver(&window, payload.url());
                advertise_native_update(&window, payload.url());
                advertise_workbench_origin(&window, payload.url());
                #[cfg(target_os = "macos")]
                sync_live_fullscreen(&window, true);
            }
        });
        #[cfg(target_os = "macos")]
        let builder = builder
            .title_bar_style(tauri::TitleBarStyle::Overlay)
            .hidden_title(true)
            .traffic_light_position(macos_traffic_light_position());
        let built = builder.build();
        match built {
            // 连上了：预览窗口让位（菜单里仍可打开）
            Ok(_) => {
                if let Some(preview) = handle.get_webview_window("main") {
                    let _ = preview.close();
                }
                if let Some(welcome) = welcome {
                    let _ = welcome.set_focus();
                }
            }
            Err(error) => eprintln!("无法打开主窗口: {error}"),
        }
    })
    .map_err(|e| e.to_string())
}

const CONSENT: &str = "consent";

/// Claude Code 这类本机 AI 应用登录时会打开 `/autorizar` 确认页，可主人在系统浏览器里登录不了
/// （主人令牌只在本进程手里）。这里盯着后端：本机应用一发起授权，就在已登录的小窗口里打开确认页。
/// 点「允许」后页面跳往应用的回调地址，那是别的地址，交给系统浏览器送到应用手里，小窗口随即关掉。
/// 后端换了端口（重连）就停下，由新连接自己的线程接着看。
fn watch_consents(app: tauri::AppHandle, port: u16, token: String) {
    std::thread::spawn(move || {
        let mut opened = std::collections::HashSet::new();
        loop {
            std::thread::sleep(std::time::Duration::from_millis(1500));
            if app.state::<LiveAddress>().port() != port {
                return;
            }
            for id in backend::consent_requests(port, &token) {
                if opened.insert(id.clone()) {
                    open_consent(&app, port, &id);
                }
            }
        }
    });
}

fn open_consent(app: &tauri::AppHandle, port: u16, id: &str) {
    let Ok(url) = backend::consent_url(port, id).parse::<tauri::Url>() else { return; };
    let handle = app.clone();
    let _ = app.run_on_main_thread(move || {
        if let Some(window) = handle.get_webview_window(CONSENT) {
            let _ = window.navigate(url);
            let _ = window.show();
            let _ = window.set_focus();
            return;
        }
        let closer = handle.clone();
        let built = desktop_window(&handle, CONSENT, WebviewUrl::External(url))
            .title("连接 AI 应用")
            .inner_size(560.0, 760.0)
            .center()
            .on_navigation(move |target| {
                if backend::own_page(target, port) {
                    return true;
                }
                // 应用的回调（本机回环或 cursor://）：交给系统去打开，确认页的事办完了
                if matches!(target.scheme(), "https" | "http" | "cursor") {
                    let _ = tauri_plugin_opener::open_url(target.as_str(), None::<&str>);
                    let later = closer.clone();
                    let _ = closer.run_on_main_thread(move || {
                        if let Some(window) = later.get_webview_window(CONSENT) {
                            let _ = window.close();
                        }
                    });
                }
                false
            })
            .on_new_window(|_, _| NewWindowResponse::Deny)
            .build();
        match built {
            Ok(window) => { let _ = window.set_focus(); }
            Err(error) => eprintln!("无法打开授权确认窗口: {error}"),
        }
    });
}

fn main() {
    let context = tauri::generate_context!();
    #[cfg(target_os = "windows")]
    let context = {
        let mut context = context;
        if stable_update::is_msix() {
            use tauri::utils::config::AppDirectoriesOverride;
            // The two installers can coexist. Never open the NSIS user's database from both apps.
            context.config_mut().app.app_directories_override = Some(AppDirectoriesOverride::Root(
                "$LOCALDATA/com.vorto.vortoone/store-home".into(),
            ));
        }
        context
    };
    if std::env::args_os().any(|arg| arg == "--check-standalone") {
        #[cfg(any(target_os = "windows", target_os = "linux"))]
        if is_stable_channel(context.config()) && !stable_update::supported() && !stable_update::is_msix() {
            eprintln!("安装验收失败：正式版安装包缺少更新组件所需的安装类型。");
            std::process::exit(1);
        }
        let result = tauri::utils::platform::resource_dir(context.package_info(), &tauri::utils::Env::default())
            .map_err(|error| error.to_string())
            .and_then(|resources| backend::verify_standalone(&resources, &context.package_info().version.to_string()));
        match result {
            #[cfg(target_os = "windows")]
            Ok(()) if stable_update::is_msix() => println!(
                "{{\"standalone\":true,\"freshProfile\":true,\"login\":true,\"ui\":true,\"inferenceSent\":false,\"msix\":true,\"nativeUpdater\":{}}}",
                stable_update::supported(),
            ),
            Ok(()) => println!("{{\"standalone\":true,\"freshProfile\":true,\"login\":true,\"ui\":true,\"inferenceSent\":false}}"),
            Err(error) => { eprintln!("安装验收失败：{error}"); std::process::exit(1); }
        }
        return;
    }
    let builder = tauri::Builder::default();
    #[cfg(target_os = "windows")]
    let builder = if stable_update::is_msix() {
        builder // The Store package has its own home and must not receive NSIS handoffs.
    } else {
        builder.plugin(tauri_plugin_single_instance::init(|app, args, _| {
            let app = app.clone();
            // Return from WM_COPYDATA before creating a new WebView2 window.
            tauri::async_runtime::spawn_blocking(move || {
                if args.len() == 1 {
                    if let Some(window) = app.get_webview_window(LIVE).or_else(|| app.get_webview_window("welcome")) {
                        let _ = window.unminimize();
                        let _ = window.show();
                        let _ = window.set_focus();
                    }
                } else if let [_, raw] = args.as_slice() {
                    shell::receive_link(&app, raw);
                }
            });
        }))
    };
    let builder = builder.plugin(tauri_plugin_dialog::init());
    #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
    let builder = if is_stable_channel(context.config()) && stable_update::supported() {
        builder
            .manage(stable_update::UpdateGate::default())
            .plugin(tauri_plugin_updater::Builder::new().build())
    } else {
        builder
    };
    #[cfg(target_os = "macos")]
    let builder = builder.manage(LiveFullscreen::default());
    builder
        .manage(backend::Backend::default())
        .manage(ConnectionGate::default())
        .manage(LiveAddress::default())
        .manage(shell::ShellState::default())
        .manage(join::Pending::default())
        .manage(connector::ConnectorManager::default())
        .invoke_handler(tauri::generate_handler![
            #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
            gray_update::gray_update_status,
            #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
            gray_update::gray_update_machine_code,
            #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
            gray_update::gray_update_enroll,
            #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
            gray_update::gray_update_open_versions,
            #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
            gray_update::gray_update_leave,
            #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
            gray_update::gray_update_check,
            #[cfg(any(target_os = "windows", target_os = "linux"))]
            gray_update::gray_update_open_enrollment,
            model_settings::model_settings_get, model_settings::model_settings_save,
            model_settings::model_settings_quick_save,
            model_settings::model_settings_set_default,
            #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
            model_settings::model_settings_list_models,
            connector::computers_get, connector::computer_pair_preview, connector::computer_pair_confirm,
            connector::computer_pair_cancel,
            connector::computer_remove, connector::computers_open, connector::computer_folder_settings,
            connector::pair_link_take,
            connector::computer_browser_share,
            connector::computer_desktop_share,
            connector::task_browser_enabled, connector::task_browser_set,
            shell::servers_get, shell::server_choose, shell::server_remove, shell::server_sign_out, shell::workspaces_get,
            shell::welcome_mode_take, shell::welcome_add, shell::discover, shell::link_take, shell::open_external,
            shell::workspace_join,
            shell::show_window, shell::hide_window, shell::app_info, shell::quit_app, shell::reveal_folder,
            shell::local_server_status, shell::local_server_install, shell::local_server_cancel, shell::local_server_start,
            shell::local_server_stop, shell::local_server_restart, shell::local_server_reach, shell::local_server_backup,
            shell::local_server_backups_set, shell::local_server_restore, shell::local_server_erase,
            shell::local_server_diagnostics, shell::tailscale_status, shell::tailscale_open, shell::keep_running,
            shell::runners_list, shell::pick_folder, shell::setup_state_get, shell::autostart_get, shell::update_install,
            shell::screen_access, shell::screen_request, shell::disk_access, shell::pair_ask, shell::runner_send,
            shell::runner_remove, shell::notify, shell::update_cancel, shell::notify_site_set,
            shell::local_server_reach_stop, shell::local_server_usage,
            shell::local_server_sync, shell::open_system_settings, shell::privacy_open, shell::setup_state_set,
            shell::autostart_set, shell::network_ask, shell::runner_add, shell::pair_link_info, shell::site_fetch,
            shell::open_versions, shell::open_model_settings, shell::open_computers, shell::check_native_update,
            shell::workbench_host_info,
        ])
        // macOS：关掉这些窗口只是藏起来；⌘Q 才退出 App。
        .on_window_event(|window, event| match event {
            tauri::WindowEvent::CloseRequested { api, .. } if hides_on_close(window.label()) => {
                api.prevent_close();
                let _ = window.hide();
            }
            #[cfg(target_os = "macos")]
            tauri::WindowEvent::Resized(_)
            | tauri::WindowEvent::Focused(true)
            | tauri::WindowEvent::ThemeChanged(_)
            | tauri::WindowEvent::ScaleFactorChanged { .. } if window.label() == LIVE => {
                if let Some(live) = window.app_handle().get_webview_window(LIVE) {
                    sync_live_fullscreen(&live, false);
                }
            }
            _ => {}
        })
        .setup(|app| {
            let stable = is_stable_channel(app.config());
            let menu = Menu::default(app.handle())?;
            let mut product_menu = SubmenuBuilder::new(app, desktop_menu_name(app.config()))
                .text("connect", "连接本机后端")
                .text("models", "模型配置…")
                .text("executors", "AI 接入…")
                .text("computers", "连接的电脑…")
                .separator();
            if !stable {
                product_menu = product_menu
                    .text("desktop", "桌面界面（示例数据）")
                    .text("characters", "史莱姆外观");
            }
            product_menu = product_menu
                .text("settings", "偏好设置…")
                .text("welcome", "添加或切换服务…")
                .text("move-out", "搬家：导出并停用这里…")
                .text("move-in", "从搬家包导入…");
            if !stable {
                product_menu = product_menu.text("preferences", "偏好设置预览（示例数据）");
            }
            product_menu = product_menu.separator().text("versions", "版本管理");
            if stable {
                #[cfg(target_os = "windows")]
                if stable_update::is_msix() {
                    product_menu = product_menu.text("report-ai-content", "举报 AI 生成内容…");
                }
                #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
                if stable_update::supported() {
                    product_menu = product_menu.text("check-update", "检查更新…");
                }
                #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
                if !stable_update::is_msix() {
                    product_menu = product_menu.text("stable", "下载最新版本…");
                }
            } else {
                product_menu = product_menu
                    .text("stable", "公开稳定版下载…")
                    .text("releases", "管理 GitHub 发布…");
            }
            menu.append(&product_menu.build()?)?;
            app.set_menu(menu)?;
            app.add_capability(shell::capability())?;
            let bundled = app.path().resource_dir()?
                .join("runtime").join(backend::BUNDLED_RUNTIME).is_file();
            if stable && !bundled {
                return Err(std::io::Error::other("正式版缺少随包后端，请重新安装 VortoOne").into());
            }
            connector::resume(app.handle().clone());
            // 先打开哪个：上次选的服务；什么都还没选就是首次引导（HOME_AND_MEMBERS_DESIGN 第 4 节）
            let (config, data) = (app.path().app_config_dir()?, app.path().app_data_dir()?);
            let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_millis() as u64).unwrap_or(0);
            let local = places::read_local(&config, &data);
            let timed_hold = local.timed_hold();
            match places::opening(&places::read_servers(&config), &local, now) {
                places::Opening::Local => {
                    show(
                        app.handle(),
                        "main",
                        if bundled { "starting.html" } else { "index.html?lang=zh-Hans" },
                        if bundled { &app.package_info().name } else { "VortoOne Dev · 界面预览" },
                        1440.0,
                        960.0,
                    )?;
                    if timed_hold.is_none() { connect(app.handle().clone()); }
                }
                places::Opening::Remote { server, start_local } => {
                    if let Err(error) = shell::open_remote(app.handle(), &server, None) {
                        eprintln!("无法打开 {server}: {error}");
                        shell::open_window(app.handle(), "welcome").map_err(std::io::Error::other)?;
                    }
                    if start_local { start_backend(app.handle().clone(), false); }
                }
                places::Opening::Welcome => shell::open_window(app.handle(), "welcome").map_err(std::io::Error::other)?,
            }
            if let Some(deadline) = timed_hold {
                let generation = *app.state::<ConnectionGate>().intent().map_err(std::io::Error::other)?;
                shell::schedule_resume(app.handle().clone(), deadline, generation);
            }
            #[cfg(target_os = "windows")]
            if !stable_update::is_msix() {
                if let [_, raw] = std::env::args().collect::<Vec<_>>().as_slice() {
                    shell::receive_link(app.handle(), raw);
                }
            }
            #[cfg(any(target_os = "windows", target_os = "linux"))]
            if stable && stable_update::supported() {
                stable_update::check(app.handle().clone(), false);
            }
            #[cfg(target_os = "macos")]
            if stable && gray_update::check_at_startup(app.handle()) {
                stable_update::check(app.handle().clone(), false);
            }
            Ok(())
        })
        .on_menu_event(|app, event| {
            let result = match event.id().as_ref() {
                #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
                "check-update" if is_stable_channel(app.config()) && stable_update::supported() => {
                    stable_update::check(app.clone(), true);
                    return;
                }
                "connect" => {
                    connect(app.clone());
                    return;
                }
                "models" => show_model_settings(app),
                "executors" => show_ai_connections(app),
                "computers" => {
                    if let Err(error) = connector::open(app) { eprintln!("{error}"); }
                    return;
                }
                "move-out" => {
                    shell::move_out(app.clone());
                    return;
                }
                "move-in" => {
                    shell::move_in(app.clone());
                    return;
                }
                #[cfg(target_os = "windows")]
                "report-ai-content" if stable_update::is_msix() => {
                    use tauri_plugin_dialog::{DialogExt, MessageDialogKind};
                    let url = format!("mailto:{AI_CONTENT_REPORT_ADDRESS}?subject=VortoOne%20AI%20content%20report");
                    if tauri_plugin_opener::open_url(url, None::<&str>).is_err() {
                        app.dialog()
                            .message(format!("请将要举报的 AI 生成内容发到 {AI_CONTENT_REPORT_ADDRESS}。"))
                            .title("举报 AI 生成内容")
                            .kind(MessageDialogKind::Info)
                            .show(|_| {});
                    }
                    return;
                }
                "settings" | "welcome" => {
                    if let Err(error) = shell::open_window(app, if event.id().as_ref() == "settings" { "prefs" } else { "welcome" }) {
                        eprintln!("无法打开窗口: {error}");
                    }
                    return;
                }
                "desktop" if !is_stable_channel(app.config()) => show(
                    app,
                    "main",
                    "index.html?lang=zh-Hans",
                    "VortoOne Dev · 界面预览",
                    1440.0,
                    960.0,
                ),
                "characters" if !is_stable_channel(app.config()) => show(
                    app,
                    "characters",
                    "character-lab.html",
                    "VortoOne Dev · 史莱姆外观",
                    1280.0,
                    960.0,
                ),
                "preferences" if !is_stable_channel(app.config()) => show(
                    app,
                    "preferences",
                    "windows/index.html?window=prefs&scenario=selfhost&lang=zh-Hans&bare=1",
                    "VortoOne Dev · 偏好设置预览",
                    1100.0,
                    800.0,
                ),
                "versions" => show_versions(app),
                "stable" | "releases" => {
                    let url = if event.id().as_ref() == "stable" {
                        STABLE
                    } else {
                        RELEASES
                    };
                    if let Err(error) = tauri_plugin_opener::open_url(url, None::<&str>) {
                        eprintln!("无法打开发布页: {error}");
                    }
                    return;
                }
                _ => return,
            };
            if let Err(error) = result {
                eprintln!("无法打开 VortoOne 窗口: {error}");
            }
        })
        .build(context)
        .expect("VortoOne failed to start")
        .run(|app, event| match event {
            // 退出时带走后端；被强杀时由后端看监护进程 pid 自己退出
            tauri::RunEvent::Exit => {
                app.state::<connector::ConnectorManager>().stop();
                app.state::<backend::Backend>().stop();
            }
            // 点 Dock 图标而没有窗口在显示：只恢复仍有连接地址的主窗口，清空后回欢迎页。
            #[cfg(target_os = "macos")]
            tauri::RunEvent::Reopen { has_visible_windows: false, .. } => {
                let address = app.state::<LiveAddress>();
                if let Some(window) = address.reopen_labels().iter().find_map(|label| app.get_webview_window(label)) {
                    let _ = window.show();
                    let _ = window.unminimize();
                    let _ = window.set_focus();
                }
            }
            // Info.plist 登记的链接，冷启动时也走这里。
            #[cfg(target_os = "macos")]
            tauri::RunEvent::Opened { urls } => {
                for url in urls {
                    if gray_update::accepted_enrollment_link(url.as_str()) {
                        if let Err(error) = gray_update::open_enrollment(app) {
                            eprintln!("无法打开设备登记窗口: {error}");
                        }
                        continue;
                    }
                    shell::receive_link(app, url.as_str());
                }
            }
            _ => {}
        });
}

#[cfg(test)]
mod tests {
    #[test]
    #[cfg(target_os = "macos")]
    fn personal_codex_handoff_keeps_the_original_route_and_checks_the_explicit_session() {
        let origin = "http://127.0.0.1:4321";
        let org = "00000000-0000-0000-0000-000000000001";
        let agent = "00000000-0000-0000-0000-000000000002";
        let session = "00000000-0000-0000-0000-000000000003";
        let thread = "00000000-0000-0000-0000-000000000004";
        let dm = format!("{origin}/org/{org}/dm/agent/{agent}");
        let manager = format!("{origin}/org/{org}/codex-sessions");
        let legacy: tauri::Url = format!("{origin}{OPEN_PERSONAL_CODEX_PREFIX}{thread}").parse().unwrap();
        let handoff: tauri::Url = format!("{origin}{OPEN_PERSONAL_CODEX_PREFIX}{agent}/{session}/{thread}")
            .parse().unwrap();
        let original: tauri::Url = dm.parse().unwrap();
        let selected: tauri::Url = format!("{dm}?sessionId={session}").parse().unwrap();
        let list: tauri::Url = format!("{manager}?agentId={agent}").parse().unwrap();
        assert_eq!(personal_codex_thread(&original, &legacy, origin, origin), Some((org, agent, None, thread)));
        assert_eq!(personal_codex_thread(&selected, &handoff, origin, origin), Some((org, agent, Some(session), thread)));
        assert_eq!(personal_codex_thread(&list, &handoff, origin, origin), Some((org, agent, Some(session), thread)));
        assert!(personal_codex_thread(&selected, &legacy, origin, origin).is_none());
        for wrong in [
            dm.clone(),
            format!("{dm}?sessionId={session}&sessionId=default"),
            format!("{dm}?sessionId={thread}"),
            format!("{manager}?agentId={thread}"),
            format!("{manager}?agentId={agent}&agentId={thread}"),
            format!("{origin}/org/{org}/home"),
        ] {
            assert!(personal_codex_thread(&wrong.parse().unwrap(), &handoff, origin, origin).is_none());
        }
        let spoof: tauri::Url = format!("{handoff}?sessionId=default").parse().unwrap();
        assert!(personal_codex_thread(&selected, &spoof, origin, origin).is_none());
        assert!(personal_codex_thread(&selected, &handoff, "http://127.0.0.1:4322", origin).is_none());
    }

    use super::*;

    #[test]
    fn closing_the_main_welcome_or_model_settings_window_hides_it_on_macos_only() {
        for label in [LIVE, "welcome", MODEL_SETTINGS_WINDOW, QUICK_MODEL_SETTINGS_WINDOW, DEEPSEEK_MODEL_SETTINGS_WINDOW] {
            assert_eq!(hides_on_close(label), cfg!(target_os = "macos"));
        }
        for label in ["prefs", "models", "computers", "versions"] {
            assert!(!hides_on_close(label));
        }
    }

    #[test]
    #[cfg(any(target_os = "macos", target_os = "linux", target_os = "windows"))]
    fn native_titlebar_script_receives_the_build_platform() {
        #[cfg(target_os = "macos")]
        let expected = "mac";
        #[cfg(target_os = "linux")]
        let expected = "linux";
        #[cfg(target_os = "windows")]
        let expected = "windows";
        let script = desktop_titlebar_script();
        assert!(script.ends_with(&format!("}})({expected:?}, false);"))
            || (cfg!(target_os = "macos") && script.ends_with(&format!("}})({expected:?}, true);"))));
    }

    #[test]
    fn macos_traffic_lights_center_in_the_48pt_titlebar() {
        assert_eq!(parse_darwin_major("24.6.0"), Some(24));
        assert_eq!(parse_darwin_major("27.3.0"), Some(27));
        assert_eq!(parse_darwin_major(""), None);
        assert_eq!(macos_traffic_light_position_for_darwin(Some(24)), (18.0, 22.0));
        assert_eq!(macos_traffic_light_position_for_darwin(Some(25)), (18.0, 26.0));
        assert_eq!(macos_traffic_light_position_for_darwin(Some(27)), (18.0, 26.0));
        assert_eq!(macos_traffic_light_position_for_darwin(None), (18.0, 22.0));
    }

    #[test]
    fn download_matches_only_a_transfer_id_without_parameters() {
        let id = "a".repeat(32);
        let prefix = "https://home.example/api/computers/downloads/";
        let url = tauri::Url::parse(&format!("{prefix}{id}")).unwrap();
        assert!(computer_download(&url));
        for tail in [format!("{id}/extra"), format!("{id}?next=1"), format!("{id}#preview"), "x".repeat(32)] {
            assert!(!computer_download(&tauri::Url::parse(&format!("{prefix}{tail}")).unwrap()));
        }
    }

    #[test]
    fn reconnect_navigation_uses_the_current_backend_and_rejects_the_old_port() {
        let address = LiveAddress::default();
        address.set(4321);
        let nav = address.clone();
        assert!(nav.allows(&"http://127.0.0.1:4321/home".parse().unwrap()));
        address.set(4322);
        assert!(nav.allows(&"http://127.0.0.1:4322/api/auth/handover/code".parse().unwrap()));
        for rejected in ["http://127.0.0.1:4321/", "http://localhost:4322/", "https://example.test/"] {
            assert!(!nav.allows(&rejected.parse().unwrap()));
        }
    }

    #[test]
    fn maintenance_and_startup_share_admission_but_stop_can_cancel_a_waiting_start() {
        let gate = ConnectionGate::default();
        let startup = *gate.intent().unwrap();
        let starting = gate.0.lock().unwrap();
        assert_eq!(gate.maintenance().unwrap_err(), "local-server-busy");
        {
            let mut intent = gate.intent().unwrap();
            *intent += 1;
        }
        assert!(!gate.is_current(startup));
        drop(starting);

        let backing_up = gate.maintenance().unwrap();
        assert!(gate.0.try_lock().is_err());
        drop(backing_up);
        assert!(gate.0.try_lock().is_ok());
        assert!(gate.is_current(startup + 1));
    }

    #[test]
    fn background_resume_cannot_replace_a_workspace_selected_after_start() {
        let address = LiveAddress::default();
        let initially_visible = address.origin();
        address.set_origin("http://127.0.0.1:5000", 0);
        assert!(!address.replace_if_current(&initially_visible, 4000));
        assert_eq!(address.origin(), "http://127.0.0.1:5000");
    }

    #[test]
    fn local_service_resume_only_reopens_the_local_workspace() {
        for mode in [BackendStart::Resume, BackendStart::TimedResume(1)] {
            assert!(!mode.opens_workspace(false, || false));
            assert!(!mode.opens_workspace(false, || true));
            assert!(!mode.opens_workspace(true, || false));
            assert!(mode.opens_workspace(true, || true));
        }
        assert!(BackendStart::Workspace.opens_workspace(false, || false));
        assert!(!BackendStart::Background.opens_workspace(true, || true));
    }

    #[test]
    #[cfg(target_os = "macos")]
    fn resetting_live_address_stops_old_navigation_and_reopens_welcome() {
        let address = LiveAddress::default();
        let watcher = address.clone();
        address.set(4321);
        let old_page = "http://127.0.0.1:4321/home".parse().unwrap();
        assert!(watcher.allows(&old_page));
        assert_eq!(watcher.reopen_labels(), [LIVE, "welcome"]);
        address.clear();
        assert_eq!(watcher.port(), 0);
        assert!(!watcher.allows(&old_page));
        assert_eq!(watcher.reopen_labels(), ["welcome"]);
        address.set(4322);
        assert!(watcher.allows(&"http://127.0.0.1:4322/home".parse().unwrap()));
        assert_eq!(watcher.reopen_labels(), [LIVE, "welcome"]);
        address.set_origin("https://example.test", 0);
        assert_eq!(watcher.reopen_labels(), [LIVE, "welcome"]);
    }

    #[test]
    fn ai_connections_menu_uses_the_current_workspace_or_enters_through_sign_in() {
        let host = "http://127.0.0.1:4321";
        let org = "00000000-0000-4000-8000-000000000001";
        let workspace = format!("{host}/org/{org}/home?other=1#old");
        let target = ai_connections_target(workspace.parse().unwrap()).unwrap();
        assert_eq!(target.as_str(), format!("{host}/org/{org}/settings/usage?executors=1"));
        let target = ai_connections_target(format!("{host}/login").parse().unwrap()).unwrap();
        assert_eq!(target.as_str(), format!("{host}/?open=ai"));
        assert!(ai_connections_target("tauri://localhost/starting.html".parse().unwrap()).is_none());
    }

    #[test]
    fn model_settings_navigation_only_accepts_managed_setup_and_home_pages() {
        let managed = "http://127.0.0.1:4321";
        let page = format!("{managed}/onboarding").parse().unwrap();
        let command = format!("{managed}{SETUP_MODEL_PATH}").parse().unwrap();
        assert!(setup_model_navigation(&page, &command, managed, managed));
        let home = format!("{managed}/org/123/home").parse().unwrap();
        assert!(setup_model_navigation(&home, &command, managed, managed));
        let usage = format!("{managed}/org/123/settings/usage").parse().unwrap();
        assert!(setup_model_navigation(&usage, &command, managed, managed));
        let quick = format!("{managed}{QUICK_SETUP_MODEL_PATH}").parse().unwrap();
        assert!(setup_model_navigation(&page, &quick, managed, managed));
        assert!(setup_model_navigation(&home, &quick, managed, managed));
        assert!(setup_model_navigation(&usage, &quick, managed, managed));
        let deepseek = format!("{managed}{DEEPSEEK_SETUP_MODEL_PATH}").parse().unwrap();
        assert!(is_native_action_path(DEEPSEEK_SETUP_MODEL_PATH));
        assert!(setup_model_navigation(&usage, &deepseek, managed, managed));
        assert!(!setup_model_navigation(&home, &deepseek, managed, managed));
        assert!(!setup_model_navigation(&page, &deepseek, managed, managed));
        let wrong_deepseek = format!("{managed}{DEEPSEEK_SETUP_MODEL_PATH}?provider=other").parse().unwrap();
        assert!(!setup_model_navigation(&usage, &wrong_deepseek, managed, managed));
        let dm = format!("{managed}/org/123/dm/agent/456").parse().unwrap();
        assert!(setup_model_navigation(&dm, &quick, managed, managed));
        assert!(setup_model_navigation(&dm, &command, managed, managed));
        let thread = format!("{managed}/org/123/dm/agent/456/extra").parse().unwrap();
        assert!(!setup_model_navigation(&thread, &quick, managed, managed));
        assert!(is_native_action_path(QUICK_SETUP_MODEL_PATH));
        for wrong_page in [
            format!("{managed}/settings"),
            format!("{managed}/org//home"),
            format!("{managed}/org//settings/usage"),
            format!("{managed}/org/123/home/extra"),
            format!("{managed}/org/123/settings/usage/extra"),
            format!("{managed}/org/123/dm/agent/456/extra"),
            "http://127.0.0.1:4322/org/123/home".to_string(),
        ] {
            assert!(!setup_model_navigation(&wrong_page.parse().unwrap(), &command, managed, managed));
        }
        let remote = "https://example.test";
        assert!(!setup_model_navigation(&page, &command, remote, managed));
        for target in [
            "http://127.0.0.1:4321/onboarding/native-model-settings?or=1",
            "http://127.0.0.1:4321/onboarding/native-model-settings#anything",
            "http://user@127.0.0.1:4321/onboarding/native-model-settings",
            "http://127.0.0.1:4322/onboarding/native-model-settings",
            "https://example.test/onboarding/native-model-settings",
        ] {
            assert!(!setup_model_navigation(&page, &target.parse().unwrap(), managed, managed));
        }
    }

    #[test]
    #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
    fn native_update_navigation_requires_the_current_local_workspace_about_page() {
        let managed = "http://127.0.0.1:4321";
        let page = format!("{managed}/org/123/settings/about").parse().unwrap();
        let command = format!("{managed}{NATIVE_UPDATE_CHECK_PATH}").parse().unwrap();
        assert!(native_update_navigation(&page, &command, managed, managed));
        assert!(!native_update_navigation(&page, &command, "http://127.0.0.1:4322", managed));

        for source in [
            "http://127.0.0.1:4321/settings/about",
            "http://127.0.0.1:4321/org//settings/about",
            "http://127.0.0.1:4321/org/123/456/settings/about",
            "http://127.0.0.1:4321/org/123/settings/about/",
            "http://127.0.0.1:4321/org/123/settings/models",
            "http://127.0.0.1:4322/org/123/settings/about",
            "http://localhost:4321/org/123/settings/about",
            "http://user:pass@127.0.0.1:4321/org/123/settings/about",
            "https://example.test/org/123/settings/about",
        ] {
            assert!(!native_update_navigation(&source.parse().unwrap(), &command, managed, managed), "{source}");
        }
        for target in [
            "http://127.0.0.1:4321/settings/native-check-update/extra",
            "http://127.0.0.1:4321/settings/native-check-update?",
            "http://127.0.0.1:4321/settings/native-check-update#",
            "http://user:pass@127.0.0.1:4321/settings/native-check-update",
            "http://127.0.0.1:4322/settings/native-check-update",
            "https://example.test/settings/native-check-update",
        ] {
            assert!(!native_update_navigation(&page, &target.parse().unwrap(), managed, managed), "{target}");
        }
    }

    #[test]
    #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
    fn native_update_availability_follows_only_the_managed_origin() {
        let managed = "http://127.0.0.1:4321";
        let local = format!("{managed}/org/123/home").parse().unwrap();
        let old = "http://127.0.0.1:4320";
        assert!(native_update_origin(&local, managed, managed));
        assert!(!native_update_origin(&local, managed, old));
        assert!(!native_update_origin(&local, old, managed));
        for origin in ["https://example.test", "https://192.168.10.1:4321"] {
            let page = format!("{origin}/org/123/home").parse().unwrap();
            assert!(!native_update_origin(&page, origin, managed), "{origin}");
            assert!(!native_update_origin(&page, origin, origin), "{origin}");
        }
    }

    #[test]
    fn workbench_sidecar_origin_advertises_only_loopback_to_active_live_origin() {
        let managed = "http://127.0.0.1:4321";
        let local_page: tauri::Url = format!("{managed}/workbench").parse().unwrap();
        assert_eq!(
            workbench_origin_for_page(&local_page, managed, managed).as_deref(),
            Some(managed)
        );
        // Dual-connection: remote enterprise server connected in live window + local loopback sidecar.
        let enterprise = "https://workspace.acme.example";
        let enterprise_page: tauri::Url = format!("{enterprise}/workbench").parse().unwrap();
        assert_eq!(
            workbench_origin_for_page(&enterprise_page, enterprise, managed).as_deref(),
            Some(managed)
        );
        // Reject mismatched page origin, empty live origin, or non-loopback managed origin.
        let evil_page: tauri::Url = "https://evil.example/workbench".parse().unwrap();
        assert_eq!(workbench_origin_for_page(&evil_page, enterprise, managed), None);
        assert_eq!(workbench_origin_for_page(&local_page, "", managed), None);
        assert_eq!(
            workbench_origin_for_page(&enterprise_page, enterprise, "https://remote.sidecar.example"),
            None
        );
    }

    #[test]
    fn only_the_live_backend_can_drag_its_own_window() {
        use tauri::ipc::RuntimeCapability;
        use tauri::utils::acl::capability::{CapabilityFile, PermissionEntry};
        let CapabilityFile::Capability(cap) = live_window_capability(4321).build() else { panic!("one capability expected") };
        assert!(!cap.local);
        assert!(cap.windows.is_empty());
        assert_eq!(cap.webviews, [LIVE]);
        assert_eq!(cap.remote.unwrap().urls, ["http://127.0.0.1:4321/*"]);
        let permissions: Vec<_> = cap.permissions.iter().map(|permission| match permission {
            PermissionEntry::PermissionRef(id) => id.get().to_owned(),
            _ => panic!("unscoped window permission expected"),
        }).collect();
        assert_eq!(permissions, ["core:window:allow-start-dragging", "core:window:allow-internal-toggle-maximize"]);
    }

    #[test]
    fn navigation_stays_in_packaged_pages() {
        for url in [
            "tauri://localhost/index.html?lang=zh-Hans",
            "http://tauri.localhost/versions.html",
            "about:blank",
        ] {
            assert!(packaged_url(&url.parse().unwrap()), "{url}");
        }
        for url in [
            "https://github.com/DingHappy/VortoOne",
            "https://tauri.localhost/index.html",
            "http://tauri.localhost:8080/index.html",
            "tauri://localhost:8080/index.html",
            "tauri://user@localhost/index.html",
            "http://user:pass@tauri.localhost/index.html",
            "http://tauri.localhost.evil/",
            "tauri://remote/index.html",
            "file:///etc/passwd",
            "javascript:alert(1)",
        ] {
            assert!(!packaged_url(&url.parse().unwrap()), "{url}");
        }
        assert!(packaged_page(&"tauri://localhost/shell/index.html".parse().unwrap(), "shell/index.html"));
        assert!(packaged_page(&"http://tauri.localhost/computers.html".parse().unwrap(), "/computers.html"));
        for bad in [
            "about:blank",
            "tauri://localhost/shell/index.html?x=1",
            "tauri://localhost/shell/index.html#frag",
            "http://tauri.localhost:8080/shell/index.html",
            "tauri://user@localhost/shell/index.html",
        ] {
            assert!(!packaged_page(&bad.parse().unwrap(), "shell/index.html"), "{bad}");
        }
    }

    #[test]
    fn new_window_links_route_external_to_browser_and_block_native_triggers() {
        let address = LiveAddress::default();
        address.set(4321);
        for external in [
            "https://vortoone.com/docs/",
            "http://example.com/guide",
            "mailto:support@vortoone.com",
            "tel:+1234567890",
        ] {
            assert_eq!(
                classify_new_window(&external.parse().unwrap(), &address),
                NewWindowAction::OpenExternal,
                "{external}"
            );
        }
        assert_eq!(
            classify_new_window(&"http://127.0.0.1:4321/org/123/home".parse().unwrap(), &address),
            NewWindowAction::NavigateLive
        );
        assert!(is_browser_sign_in(
            &"http://127.0.0.1:4321/desktop/sign-in?provider=google&request=abc".parse().unwrap(),
            &address
        ));
        assert_eq!(
            classify_new_window(
                &"http://127.0.0.1:4321/desktop/sign-in?provider=google&request=abc".parse().unwrap(),
                &address
            ),
            NewWindowAction::OpenExternal
        );
        assert!(!is_browser_sign_in(
            &"http://127.0.0.1:4322/desktop/sign-in?provider=google&request=abc".parse().unwrap(),
            &address
        ));
        assert!(!is_browser_sign_in(
            &"http://127.0.0.1:4321/desktop/sign-in#frag".parse().unwrap(),
            &address
        ));
        for denied in [
            "http://127.0.0.1:4321/onboarding/native-model-settings",
            "http://127.0.0.1:4321/settings/native-check-update",
            "http://127.0.0.1:4321/settings/native-open-codex/abc",
            "http://127.0.0.1:4321/settings/native-open-opencode/abc",
            "javascript:alert(1)",
            "file:///etc/passwd",
            "vortoone://connect?server=https://evil.example",
        ] {
            assert_eq!(
                classify_new_window(&denied.parse().unwrap(), &address),
                NewWindowAction::Deny,
                "{denied}"
            );
        }
    }
}
