//! The master key that encrypts this computer's saved credentials (docs/CREDENTIAL_ENCRYPTION.md): AI keys, service
//! keys and mailbox auth codes in the local service's home. It never sits in the home, so home backups hold
//! ciphertext only.
//!
//! - macOS: in the system keychain. A marker file next to the home records that one was made, so a keychain that is
//!   locked or refuses once never leads to a new key: the service then gets none, reports the key missing and
//!   overwrites nothing.
//! - Windows and Linux: a private key file next to the home, like the owner key. The service makes it on first start.
// Only macOS uses the keychain path outside tests.
#![cfg_attr(not(target_os = "macos"), allow(dead_code))]
use crate::connector_secrets::{SecretRef, SecretStore, Storage};
use std::{
    fs,
    io::Read,
    path::{Path, PathBuf},
    process::Command,
};

/// Next to `home/`: the key file the service makes (Windows, Linux, or a macOS build without a keychain channel).
pub const KEY_FILE: &str = "master.key";
/// Next to `home/` on macOS: says the key is in the keychain.
pub const RECORD_FILE: &str = "master-key";
const RECORD: &[u8] = b"keychain\n";

/// How the local service gets the key.
#[derive(Debug, PartialEq, Eq)]
pub enum MasterKey {
    /// Handed over as `VORTOONE_MASTER_KEY` (from the keychain).
    Inline(String),
    /// The service reads, or makes, this file (`VORTOONE_MASTER_KEY_FILE`).
    File(PathBuf),
    /// The keychain holds one but won't give it now: the service gets none and says the key is missing.
    Unavailable,
}

/// Sets the service's key variables, dropping any this process inherited.
pub fn hand_over(command: &mut Command, key: &MasterKey) {
    command.env_remove("VORTOONE_MASTER_KEY");
    command.env_remove("VORTOONE_MASTER_KEY_FILE");
    match key {
        MasterKey::Inline(value) => {
            command.env("VORTOONE_MASTER_KEY", value);
        }
        MasterKey::File(path) => {
            command.env("VORTOONE_MASTER_KEY_FILE", path);
        }
        MasterKey::Unavailable => {}
    }
}

/// The key for the local service whose home is `data/home`. `channel` is the app's keychain channel; without one
/// (an unknown build) macOS falls back to the key file.
pub fn for_local_service(data: &Path, channel: Option<&'static str>) -> MasterKey {
    #[cfg(target_os = "macos")]
    if let Some(channel) = channel {
        let store = crate::connector_secrets::SystemStore {
            directory: data.to_owned(),
            channel,
        };
        return from_keychain(&data.join(RECORD_FILE), &store);
    }
    let _ = channel;
    MasterKey::File(data.join(KEY_FILE))
}

/// The keychain slot. The nil home is the rollout credentials' namespace; slot 3 follows their 0–2.
fn slot() -> SecretRef {
    SecretRef {
        home: "00000000000000000000000000000000".into(),
        connector: "00000000000000000000000000000003".into(),
    }
}

/// The keychain path, behind `SecretStore` so it can be tried without a keychain.
pub(crate) fn from_keychain(record: &Path, store: &dyn SecretStore) -> MasterKey {
    let key = slot();
    match fs::symlink_metadata(record) {
        Ok(_) => {
            if read_record(record).as_deref() != Some(RECORD) {
                return MasterKey::Unavailable;
            }
            match store.get(&key, Storage::Keychain) {
                Ok(value) if valid(&value) => MasterKey::Inline(value),
                _ => MasterKey::Unavailable,
            }
        }
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            // One already in the keychain (the data folder was cleared, the keychain kept): use it, never replace it.
            let value = match store.get(&key, Storage::Keychain) {
                Ok(value) if valid(&value) => value,
                _ => {
                    let Some(fresh) = new_key() else {
                        return MasterKey::Unavailable;
                    };
                    if store.put(&key, Storage::Keychain, &fresh).is_err() {
                        return MasterKey::Unavailable;
                    }
                    fresh
                }
            };
            if crate::connector_secrets::atomic_private_write(record, RECORD).is_err() {
                return MasterKey::Unavailable;
            }
            MasterKey::Inline(value)
        }
        Err(_) => MasterKey::Unavailable,
    }
}

fn read_record(path: &Path) -> Option<Vec<u8>> {
    let meta = fs::symlink_metadata(path).ok()?;
    if !meta.is_file() || meta.len() > 64 {
        return None;
    }
    let mut bytes = Vec::new();
    fs::File::open(path)
        .ok()?
        .take(64)
        .read_to_end(&mut bytes)
        .ok()?;
    Some(bytes)
}

/// 32 random bytes in standard base64 (what the service reads).
fn new_key() -> Option<String> {
    let mut bytes = [0u8; 32];
    getrandom::fill(&mut bytes).ok()?;
    Some(base64(&bytes))
}

fn valid(value: &str) -> bool {
    value.len() == 44
        && value.ends_with('=')
        && value
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"+/=".contains(&c))
}

fn base64(bytes: &[u8]) -> String {
    const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity(bytes.len().div_ceil(3) * 4);
    for chunk in bytes.chunks(3) {
        let n = (chunk[0] as u32) << 16
            | (*chunk.get(1).unwrap_or(&0) as u32) << 8
            | *chunk.get(2).unwrap_or(&0) as u32;
        for i in 0..4 {
            if i <= chunk.len() {
                out.push(TABLE[(n >> (18 - 6 * i) & 63) as usize] as char);
            } else {
                out.push('=');
            }
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{cell::RefCell, collections::HashMap};

    #[derive(Default)]
    struct Fake {
        items: RefCell<HashMap<String, String>>,
        get_fails: bool,
        put_fails: bool,
        puts: RefCell<u32>,
    }

    impl SecretStore for Fake {
        fn put(&self, key: &SecretRef, storage: Storage, secret: &str) -> Result<(), String> {
            assert!(storage == Storage::Keychain);
            *self.puts.borrow_mut() += 1;
            if self.put_fails {
                return Err("locked".into());
            }
            self.items
                .borrow_mut()
                .insert(key.connector.clone(), secret.into());
            Ok(())
        }
        fn get(&self, key: &SecretRef, _: Storage) -> Result<String, String> {
            if self.get_fails {
                return Err("locked".into());
            }
            self.items
                .borrow()
                .get(&key.connector)
                .cloned()
                .ok_or_else(|| "missing".into())
        }
        fn delete(&self, key: &SecretRef, _: Storage) -> Result<(), String> {
            self.items.borrow_mut().remove(&key.connector);
            Ok(())
        }
    }

    fn folder(name: &str) -> PathBuf {
        let dir =
            std::env::temp_dir().join(format!("vortoone-master-key-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn inline(key: MasterKey) -> String {
        match key {
            MasterKey::Inline(value) => value,
            other => panic!("expected a key, got {other:?}"),
        }
    }

    #[test]
    fn base64_matches_the_standard_alphabet() {
        assert_eq!(base64(b""), "");
        assert_eq!(base64(b"f"), "Zg==");
        assert_eq!(base64(b"fo"), "Zm8=");
        assert_eq!(base64(b"foo"), "Zm9v");
        assert_eq!(base64(&[0xfb, 0xff, 0xfe]), "+//+");
        assert!(valid(&new_key().unwrap()));
    }

    #[test]
    fn the_first_start_makes_a_key_and_later_starts_get_the_same_one() {
        let dir = folder("first");
        let record = dir.join(RECORD_FILE);
        let store = Fake::default();
        let first = inline(from_keychain(&record, &store));
        assert!(valid(&first));
        assert_eq!(fs::read(&record).unwrap(), RECORD);
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            assert_eq!(
                fs::metadata(&record).unwrap().permissions().mode() & 0o777,
                0o600
            );
        }
        assert_eq!(inline(from_keychain(&record, &store)), first);
        assert_eq!(*store.puts.borrow(), 1);
        assert!(!String::from_utf8_lossy(&fs::read(&record).unwrap()).contains(&first));
    }

    #[test]
    fn a_keychain_that_refuses_after_a_key_was_made_never_leads_to_a_new_key() {
        let dir = folder("refuses");
        let record = dir.join(RECORD_FILE);
        let made = Fake::default();
        inline(from_keychain(&record, &made));
        let locked = Fake {
            get_fails: true,
            ..Fake::default()
        };
        assert_eq!(from_keychain(&record, &locked), MasterKey::Unavailable);
        assert_eq!(*locked.puts.borrow(), 0);
    }

    #[test]
    fn a_key_already_in_the_keychain_is_used_not_replaced() {
        let dir = folder("kept");
        let store = Fake::default();
        let existing = base64(&[7u8; 32]);
        store
            .items
            .borrow_mut()
            .insert(slot().connector, existing.clone());
        assert_eq!(
            inline(from_keychain(&dir.join(RECORD_FILE), &store)),
            existing
        );
        assert_eq!(*store.puts.borrow(), 0);
    }

    #[test]
    fn nothing_is_handed_over_when_the_keychain_cannot_store_or_the_record_is_odd() {
        let dir = folder("odd");
        let record = dir.join(RECORD_FILE);
        let refusing = Fake {
            put_fails: true,
            ..Fake::default()
        };
        assert_eq!(from_keychain(&record, &refusing), MasterKey::Unavailable);
        assert!(!record.exists());
        fs::write(&record, b"something else\n").unwrap();
        let store = Fake::default();
        store
            .items
            .borrow_mut()
            .insert(slot().connector, base64(&[1u8; 32]));
        assert_eq!(from_keychain(&record, &store), MasterKey::Unavailable);
    }

    #[test]
    fn the_service_gets_exactly_one_way_to_the_key() {
        let env_of = |command: &Command, name: &str| {
            command
                .get_envs()
                .find(|(key, _)| *key == name)
                .and_then(|(_, value)| value.map(|v| v.to_string_lossy().to_string()))
        };
        let mut command = Command::new("true");
        command.env("VORTOONE_MASTER_KEY_FILE", "/elsewhere/master.key");
        hand_over(&mut command, &MasterKey::Inline("k".repeat(44)));
        assert_eq!(
            env_of(&command, "VORTOONE_MASTER_KEY"),
            Some("k".repeat(44))
        );
        assert_eq!(env_of(&command, "VORTOONE_MASTER_KEY_FILE"), None);
        hand_over(
            &mut command,
            &MasterKey::File(PathBuf::from("/data/master.key")),
        );
        assert_eq!(env_of(&command, "VORTOONE_MASTER_KEY"), None);
        assert_eq!(
            env_of(&command, "VORTOONE_MASTER_KEY_FILE").as_deref(),
            Some("/data/master.key")
        );
        hand_over(&mut command, &MasterKey::Unavailable);
        assert_eq!(env_of(&command, "VORTOONE_MASTER_KEY"), None);
        assert_eq!(env_of(&command, "VORTOONE_MASTER_KEY_FILE"), None);
    }

    #[test]
    fn without_a_keychain_channel_the_service_keeps_a_key_file_next_to_the_home() {
        let dir = folder("file");
        assert_eq!(
            for_local_service(&dir, None),
            MasterKey::File(dir.join(KEY_FILE))
        );
        #[cfg(not(target_os = "macos"))]
        assert_eq!(
            for_local_service(&dir, Some(crate::connector_secrets::STABLE_CHANNEL)),
            MasterKey::File(dir.join(KEY_FILE))
        );
    }
}
