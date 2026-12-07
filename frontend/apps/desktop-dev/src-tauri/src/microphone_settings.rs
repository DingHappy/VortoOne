use tauri::{AppHandle, Manager, Url};

pub const PATH: &str = "/settings/native-open-microphone";
const SETTINGS: &str = "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone";

fn accepts(source: &Url, target: &Url, live: &str) -> bool {
    !live.is_empty()
        && source.username().is_empty()
        && source.password().is_none()
        && crate::places::origin(source.as_str()).as_deref() == Some(live)
        && target.username().is_empty()
        && target.password().is_none()
        && crate::places::origin(target.as_str()).as_deref() == Some(live)
        && target.path() == PATH
        && target.query().is_none()
        && target.fragment().is_none()
}

pub fn open(app: &AppHandle, target: &Url) {
    let Some(window) = app.get_webview_window(crate::LIVE) else {
        return;
    };
    let Ok(source) = window.url() else { return };
    if !accepts(&source, target, &app.state::<crate::LiveAddress>().origin()) {
        return;
    }
    if let Err(error) = tauri_plugin_opener::open_url(SETTINGS, None::<&str>) {
        eprintln!("无法打开麦克风设置: {error}");
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_current_desktop_workspace_can_open_microphone_settings() {
        let live = "http://127.0.0.1:49232";
        let source = format!("{live}/org/home/c/general").parse().unwrap();
        let target = format!("{live}{PATH}").parse().unwrap();
        assert!(accepts(&source, &target, live));
        assert!(!accepts(
            &"https://elsewhere.example/".parse().unwrap(),
            &target,
            live
        ));
        for invalid in [
            format!("{live}{PATH}?pane=camera"),
            format!("{live}{PATH}#extra"),
            format!("{live}/other"),
            format!("https://elsewhere.example{PATH}"),
            format!("http://wrong@127.0.0.1:49232{PATH}"),
        ] {
            assert!(
                !accepts(&source, &invalid.parse().unwrap(), live),
                "{invalid}"
            );
        }
    }
}
