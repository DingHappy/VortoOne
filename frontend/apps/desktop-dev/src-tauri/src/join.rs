//! Workspace invitations go to the bundled local client only. Neither the one-use
//! handover URL nor a saved server address ever contains an invitation.
use crate::{backend, connector_secrets, places, ConnectionGate, LiveAddress, LIVE};
use base64::{engine::general_purpose::URL_SAFE_NO_PAD, Engine};
use std::{
    sync::Mutex,
    time::{Duration, Instant},
};
use tauri::Manager;

const NATIVE: &str = "vortoone://join/";
const PREVIEW: &str = "vortoone-preview://join/";
const JOIN: &str = "/desktop/join";
const FAILED: &str = "无法在本机打开工作区邀请。";

pub struct Invitation {
    route: String,
    secret: String,
}

impl Invitation {
    pub fn parse(raw: &str) -> Option<Self> {
        let rest = [
            NATIVE,
            PREVIEW,
            "https://vortoone.com/join/",
            "https://account.vortoone.com/connect/h/",
            "https://account.vortotech.com/connect/h/",
        ]
        .iter()
        .find_map(|prefix| raw.strip_prefix(prefix))?;
        let (route, secret) = rest.split_once("#invite=")?;
        if !connector_secrets::identifier(route) || secret.len() != 43 {
            return None;
        }
        let bytes = URL_SAFE_NO_PAD.decode(secret).ok()?;
        if bytes.len() != 32
            || !matches!(bytes[0], 0..=2)
            || URL_SAFE_NO_PAD.encode(&bytes) != secret
        {
            return None;
        }
        Some(Self {
            route: route.into(),
            secret: secret.into(),
        })
    }
}

pub fn is_native(raw: &str, channel: &str) -> bool {
    let prefix = match channel {
        connector_secrets::PREVIEW_CHANNEL => PREVIEW,
        connector_secrets::STABLE_CHANNEL | connector_secrets::DEV_CHANNEL => NATIVE,
        _ => return false,
    };
    raw.starts_with(prefix) && Invitation::parse(raw).is_some()
}

struct Handoff {
    invitation: Invitation,
    port: u16,
    generation: u64,
    started: Instant,
}

#[derive(Default)]
pub struct Pending(Mutex<Option<Handoff>>);

impl Pending {
    fn store(&self, invitation: Invitation, port: u16, generation: u64) -> Result<(), String> {
        *self.0.lock().map_err(|_| FAILED)? = Some(Handoff {
            invitation,
            port,
            generation,
            started: Instant::now(),
        });
        Ok(())
    }

    fn take(
        &self,
        page: &tauri::Url,
        live: &LiveAddress,
        port: u16,
        generation: u64,
    ) -> Option<Invitation> {
        if live.port() != port
            || !live.allows(page)
            || page.as_str() != format!("{}{JOIN}", backend::origin(port))
        {
            return None;
        }
        let handoff = self.0.lock().ok()?.take()?;
        if handoff.port != port
            || handoff.generation != generation
            || handoff.started.elapsed() >= Duration::from_secs(60)
        {
            return None;
        }
        Some(handoff.invitation)
    }
}

/// The fragment is installed after authentication, without a WebView navigation.
/// Check the document again inside WebKit/WebView2 in case the user switched servers.
pub fn deliver(window: &tauri::WebviewWindow, page: &tauri::Url) {
    if window.label() != LIVE || page.path() != JOIN {
        return;
    }
    let app = window.app_handle();
    let Some(port) = app.state::<backend::Backend>().local_port() else {
        return;
    };
    let gate = app.state::<ConnectionGate>();
    let Ok(generation) = gate.intent().map(|g| *g) else {
        return;
    };
    let Some(invitation) =
        app.state::<Pending>()
            .take(page, &app.state::<LiveAddress>(), port, generation)
    else {
        return;
    };
    // All interpolated fields were restricted to the exact loopback URL and
    // base64url/hex alphabets. No invite is emitted on the global event bus.
    let _ = window.eval(format!(
        "if (window.top === window && location.href === '{}') {{
            history.replaceState(history.state, '', '{}#invite={}&route={}');
            window.dispatchEvent(new Event('hashchange'));
        }}",
        page, JOIN, invitation.secret, invitation.route
    ));
}

/// Called only after explicit confirmation in the packaged welcome window.
/// Wait for any cold start instead of replacing an already running local child.
pub fn open(app: &tauri::AppHandle, invitation: Invitation) -> Result<(), String> {
    let config = app.path().app_config_dir().map_err(|_| FAILED)?;
    let data = app.path().app_data_dir().map_err(|_| FAILED)?;
    let gate = app.state::<ConnectionGate>();
    let backend = app.state::<backend::Backend>();
    let address = app.state::<LiveAddress>();
    let (generation, start) = {
        let _lock = gate.0.lock().map_err(|_| FAILED)?;
        let mut intent = gate.intent()?;
        let start = backend.local_port().is_none();
        if start {
            let bundled = app.path().resource_dir().is_ok_and(|root| {
                root.join("runtime")
                    .join(backend::BUNDLED_RUNTIME)
                    .is_file()
            });
            if !bundled && !config.join(backend::CONFIG_FILE).is_file() {
                return Err(FAILED.into());
            }
            let mut local = places::read_local(&config, &data);
            places::prepare_local_home(&data, bundled && !local.installed, None)
                .map_err(|_| FAILED)?;
            local.run = true;
            local.held = false;
            local.held_until = None;
            local.erased = None;
            places::write_local(&config, &local)?;
        }
        *intent = intent.wrapping_add(1);
        (*intent, start)
    };
    if start {
        crate::start_backend_now(app, crate::BackendStart::Background, generation)?;
    }
    let port = backend.local_port().ok_or(FAILED)?;
    let token = backend::owner_key(&data.join(places::OWNER_KEY_FILE))?;
    let url = format!("{}?desktop_join=1", backend::sign_in_url(port, &token)?)
        .parse()
        .map_err(|_| FAILED)?;
    if address.port() != port {
        app.add_capability(crate::live_window_capability(port))
            .map_err(|_| FAILED)?;
    }
    let watch = {
        let intent = gate.intent()?;
        if *intent != generation || backend.local_port() != Some(port) {
            return Err(FAILED.into());
        }
        let mut servers = places::read_servers(&config);
        servers.choose(&backend::origin(port))?;
        places::write_servers(&config, &servers)?;
        app.state::<Pending>().store(invitation, port, generation)?;
        let watch = address.port() != port;
        address.set(port);
        watch
    };
    if watch {
        crate::watch_consents(app.clone(), port, token);
    }
    crate::show_live_for_start(app, url, Some(generation))
}

#[cfg(test)]
mod tests {
    use super::*;
    use connector_secrets::{DEV_CHANNEL, PREVIEW_CHANNEL, STABLE_CHANNEL};

    fn example(prefix: &str, kind: u8) -> String {
        let mut bytes = [255u8; 32];
        bytes[0] = kind;
        format!(
            "{prefix}{}#invite={}",
            "f04a".repeat(8),
            URL_SAFE_NO_PAD.encode(bytes)
        )
    }

    #[test]
    fn native_and_pasted_invitations_use_the_same_canonical_encoding() {
        for kind in 0..=2 {
            for prefix in [
                NATIVE,
                PREVIEW,
                "https://vortoone.com/join/",
                "https://account.vortoone.com/connect/h/",
                "https://account.vortotech.com/connect/h/",
            ] {
                let raw = example(prefix, kind);
                let parsed = Invitation::parse(&raw).unwrap();
                assert_eq!(parsed.route, "f04a".repeat(8));
                assert!(raw.ends_with(&parsed.secret));
                assert_eq!(is_native(&raw, STABLE_CHANNEL), prefix == NATIVE);
                assert_eq!(is_native(&raw, DEV_CHANNEL), prefix == NATIVE);
                assert_eq!(is_native(&raw, PREVIEW_CHANNEL), prefix == PREVIEW);
                assert!(!is_native(&raw, "com.other"));
            }
        }
    }

    #[test]
    fn reject_noncanonical_links_and_arbitrary_servers() {
        let raw = example(NATIVE, 2);
        let mut alias = raw.clone();
        assert_eq!(alias.pop(), Some('8'));
        alias.push('9');
        for bad in [
            alias,
            example(NATIVE, 3),
            example("https://account.vortoone.com.other/connect/h/", 2),
            example("https://user@vortoone.com/join/", 2),
            example("http://vortoone.com/join/", 2),
            example("vortoone://join/nested/", 2),
            example("vortoone://join:82/", 2),
            format!("{raw}="),
            format!("{raw}&other=1"),
            format!("{raw}#extra"),
            raw.replace("f04a", "F04a"),
            raw.replace("#invite=", "?invite="),
            raw.replace("#invite=", "/#invite="),
            raw.replace("#invite=", "?next=bad#invite="),
        ] {
            assert!(Invitation::parse(&bad).is_none());
        }
    }

    #[test]
    fn only_the_current_managed_loopback_join_page_can_take_one_handoff() {
        let pending = Pending::default();
        let live = LiveAddress::default();
        live.set(4321);
        let join = "http://127.0.0.1:4321/desktop/join".parse().unwrap();
        let stage = || {
            pending
                .store(Invitation::parse(&example(NATIVE, 2)).unwrap(), 4321, 7)
                .unwrap()
        };
        stage();
        for wrong in [
            "https://account.vortoone.com/desktop/join",
            "http://localhost:4321/desktop/join",
            "http://127.0.0.1:4322/desktop/join",
            "http://127.0.0.1:4321/onboarding",
            "http://127.0.0.1:4321/desktop/join/",
            "http://127.0.0.1:4321/desktop/join?next=1",
            "http://127.0.0.1:4321/desktop/join#x",
        ] {
            assert!(pending
                .take(&wrong.parse().unwrap(), &live, 4321, 7)
                .is_none());
        }
        live.set_origin(&backend::origin(4321), 0);
        assert!(pending.take(&join, &live, 4321, 7).is_none());
        live.set(4321);
        assert!(pending.take(&join, &live, 4322, 7).is_none());
        assert!(pending.take(&join, &live, 4321, 7).is_some());
        assert!(pending.take(&join, &live, 4321, 7).is_none());
        stage();
        assert!(pending.take(&join, &live, 4321, 8).is_none());
        stage();
        pending.0.lock().unwrap().as_mut().unwrap().started -= Duration::from_secs(61);
        assert!(pending.take(&join, &live, 4321, 7).is_none());
    }
}
