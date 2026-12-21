//! Native MPRIS control using the Linux session bus.
use std::{collections::HashMap, time::Duration};
use zbus::{
    blocking::{Connection, Proxy, connection::Builder, fdo::DBusProxy},
    proxy::CacheProperties,
    zvariant::{OwnedObjectPath, OwnedValue},
};

const PREFIX: &str = "org.mpris.MediaPlayer2.";
const PATH: &str = "/org/mpris/MediaPlayer2";
const PLAYER: &str = "org.mpris.MediaPlayer2.Player";
const NO_TRACK: &str = "/org/mpris/MediaPlayer2/TrackList/NoTrack";

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum MediaAction {
    PlayPause,
    Previous,
    Next,
    Stop,
    Seek(i64),
    Restart,
    SetPosition {
        owner: String,
        track: String,
        position: i64,
    },
    Volume(i32),
    Mute,
    Shuffle,
    Repeat(i32),
}

#[derive(Debug, Clone, PartialEq)]
pub struct MediaPlayer {
    pub name: String,
    pub family: String,
    pub owner: String,
    pub playback: String,
    pub can_control: bool,
    pub recent: bool,
    pub volume: Option<f64>,
    pub title: Option<String>,
    pub artist: Option<String>,
    pub artwork: Option<String>,
    pub track: Option<String>,
    pub length: Option<i64>,
    pub position: Option<i64>,
    pub rate: f64,
    pub can_seek: bool,
    pub shuffle: Option<bool>,
    pub repeat: Option<String>,
}

impl MediaPlayer {
    pub fn position_after(&self, elapsed: Duration) -> Option<i64> {
        let position = self.position?;
        let advance = if self.playback == "Playing" {
            (elapsed.as_secs_f64().min(3.0) * self.rate * 1_000_000.0) as i64
        } else {
            0
        };
        Some(
            position
                .saturating_add(advance)
                .clamp(0, self.length.unwrap_or(i64::MAX)),
        )
    }
    pub fn progress(&self, elapsed: Duration) -> Option<f32> {
        let length = self.length.filter(|length| *length > 0)?;
        Some((self.position_after(elapsed)? as f64 / length as f64).clamp(0.0, 1.0) as f32)
    }
}
fn track_id(metadata: &HashMap<String, OwnedValue>) -> Option<OwnedObjectPath> {
    metadata
        .get("mpris:trackid")
        .and_then(|value| value.try_clone().ok())
        .and_then(|value| OwnedObjectPath::try_from(value).ok())
        .filter(|track| track.as_str() != NO_TRACK)
}
pub struct MediaController {
    connection: Connection,
    muted: HashMap<String, f64>,
    last_player: Option<String>,
}

type Result<T> = std::result::Result<T, String>;
fn error(error: impl std::fmt::Display) -> String {
    error.to_string()
}

fn player_family(name: &str) -> &str {
    let name = name.strip_prefix(PREFIX).unwrap_or(name);
    if let Some((family, suffix)) = name.rsplit_once(".instance") {
        let suffix = suffix.trim_start_matches('_');
        if !suffix.is_empty()
            && suffix
                .split('_')
                .all(|part| !part.is_empty() && part.bytes().all(|byte| byte.is_ascii_digit()))
        {
            return family;
        }
    }
    name
}

pub fn select_player<'a>(players: &'a [MediaPlayer], preference: &str) -> Option<&'a MediaPlayer> {
    let preference = preference.strip_prefix(PREFIX).unwrap_or(preference);
    players
        .iter()
        .filter(|player| {
            player.can_control
                && (preference.is_empty()
                    || player.family == preference
                    || player.name.strip_prefix(PREFIX) == Some(preference))
        })
        .min_by_key(|player| (player.playback != "Playing", !player.recent, &player.name))
}

impl MediaController {
    pub fn connect() -> Result<Self> {
        let connection = Builder::session()
            .map_err(error)?
            .method_timeout(Duration::from_secs(3))
            .build()
            .map_err(error)?;
        Ok(Self {
            connection,
            muted: HashMap::new(),
            last_player: None,
        })
    }

    fn proxy<'a>(&'a self, owner: &'a str) -> Result<Proxy<'a>> {
        zbus::blocking::proxy::Builder::<Proxy>::new(&self.connection)
            .destination(owner)
            .map_err(error)?
            .path(PATH)
            .map_err(error)?
            .interface(PLAYER)
            .map_err(error)?
            .cache_properties(CacheProperties::No)
            .build()
            .map_err(error)
    }

    pub fn players(&self) -> Result<Vec<MediaPlayer>> {
        let bus = DBusProxy::new(&self.connection).map_err(error)?;
        let names = bus.list_names().map_err(error)?;
        let mut players = Vec::new();
        for name in names {
            let name = name.as_str();
            if !name.starts_with(PREFIX) || name == "org.mpris.MediaPlayer2.playerctld" {
                continue;
            }
            let Ok(owner) = bus.get_name_owner(name.try_into().map_err(error)?) else {
                continue;
            };
            let Ok(proxy) = self.proxy(owner.as_str()) else {
                continue;
            };
            let Ok(playback) = proxy.get_property::<String>("PlaybackStatus") else {
                continue;
            };
            let metadata: HashMap<String, OwnedValue> =
                proxy.get_property("Metadata").unwrap_or_default();
            let title = metadata
                .get("xesam:title")
                .and_then(|value| <&str>::try_from(value).ok())
                .map(str::to_owned);
            let artist = metadata
                .get("xesam:artist")
                .and_then(|value| value.try_clone().ok())
                .and_then(|value| Vec::<String>::try_from(value).ok())
                .map(|artists| artists.join(", "));
            players.push(MediaPlayer {
                name: name.into(),
                family: player_family(name).into(),
                owner: owner.to_string(),
                playback,
                can_control: proxy.get_property("CanControl").unwrap_or(false),
                recent: self.last_player.as_deref() == Some(owner.as_str()),
                volume: proxy
                    .get_property::<f64>("Volume")
                    .ok()
                    .filter(|value| value.is_finite() && *value >= 0.0),
                title,
                artist,
                artwork: metadata
                    .get("mpris:artUrl")
                    .and_then(|value| <&str>::try_from(value).ok())
                    .filter(|value| value.len() <= 2048)
                    .map(str::to_owned),
                track: track_id(&metadata).map(|track| track.to_string()),
                length: metadata
                    .get("mpris:length")
                    .and_then(|value| i64::try_from(value).ok())
                    .filter(|length| *length > 0),
                position: proxy
                    .get_property::<i64>("Position")
                    .ok()
                    .filter(|position| *position >= 0),
                rate: proxy
                    .get_property::<f64>("Rate")
                    .ok()
                    .filter(|rate| rate.is_finite() && *rate > 0.0 && *rate <= 32.0)
                    .unwrap_or(1.0),
                can_seek: proxy.get_property("CanSeek").unwrap_or(false),
                shuffle: proxy.get_property("Shuffle").ok(),
                repeat: proxy.get_property("LoopStatus").ok(),
            });
        }
        players.sort_by(|a, b| a.name.cmp(&b.name));
        Ok(players)
    }

    pub fn execute(&mut self, preference: &str, action: MediaAction) -> Result<MediaPlayer> {
        let players = self.players()?;
        let selected = match &action {
            MediaAction::SetPosition { owner, track, .. } => players.iter().find(|player| {
                &player.owner == owner
                    && player.track.as_ref() == Some(track)
                    && player.can_control
                    && player.can_seek
            }),
            _ => select_player(&players, preference),
        };
        let player = selected
            .ok_or_else(|| {
                if preference.is_empty() {
                    "No controllable media player found".into()
                } else {
                    format!("Media player {preference} is unavailable")
                }
            })?
            .clone();
        self.muted
            .retain(|owner, _| players.iter().any(|player| player.owner == *owner));
        let restore = self.muted.get(&player.owner).copied().unwrap_or(0.5);
        let mut saved_volume = None;
        {
            let proxy = self.proxy(&player.owner)?;
            let capability = match &action {
                MediaAction::PlayPause if player.playback == "Playing" => Some("CanPause"),
                MediaAction::PlayPause => Some("CanPlay"),
                MediaAction::Previous => Some("CanGoPrevious"),
                MediaAction::Next => Some("CanGoNext"),
                MediaAction::Seek(_) | MediaAction::Restart | MediaAction::SetPosition { .. } => {
                    Some("CanSeek")
                }
                _ => None,
            };
            if let Some(capability) = capability
                && !proxy.get_property::<bool>(capability).unwrap_or(false)
            {
                return Err(format!("{} does not support this action", player.family));
            }
            match action {
                MediaAction::PlayPause => {
                    proxy.call::<_, _, ()>("PlayPause", &()).map_err(error)?
                }
                MediaAction::Previous => proxy.call::<_, _, ()>("Previous", &()).map_err(error)?,
                MediaAction::Next => proxy.call::<_, _, ()>("Next", &()).map_err(error)?,
                MediaAction::Stop => proxy.call::<_, _, ()>("Stop", &()).map_err(error)?,
                MediaAction::Seek(offset) => {
                    proxy.call::<_, _, ()>("Seek", &(offset,)).map_err(error)?
                }
                MediaAction::Restart | MediaAction::SetPosition { .. } => {
                    let metadata: HashMap<String, OwnedValue> =
                        proxy.get_property("Metadata").map_err(error)?;
                    let track = track_id(&metadata)
                        .ok_or("The media player does not expose a seekable track")?;
                    let position = match action {
                        MediaAction::SetPosition {
                            track: expected,
                            position,
                            ..
                        } => {
                            if track.as_str() != expected {
                                return Err("The media track changed during seeking".into());
                            }
                            let length = metadata
                                .get("mpris:length")
                                .and_then(|value| i64::try_from(value).ok())
                                .filter(|length| *length > 0)
                                .ok_or("Track length unavailable")?;
                            position.clamp(0, length)
                        }
                        _ => 0,
                    };
                    proxy
                        .call::<_, _, ()>("SetPosition", &(track, position))
                        .map_err(error)?;
                }
                MediaAction::Volume(_) | MediaAction::Mute => {
                    let current = player
                        .volume
                        .ok_or("The media player does not expose volume")?;
                    let volume = match action {
                        MediaAction::Volume(delta) => {
                            (current + f64::from(delta) / 100.0).clamp(0.0, 1.0)
                        }
                        MediaAction::Mute if current > 0.0 => {
                            saved_volume = Some(current);
                            0.0
                        }
                        MediaAction::Mute => restore,
                        _ => unreachable!(),
                    };
                    proxy.set_property("Volume", volume).map_err(error)?;
                }
                MediaAction::Shuffle => {
                    let current: bool = proxy.get_property("Shuffle").map_err(error)?;
                    proxy.set_property("Shuffle", !current).map_err(error)?;
                }
                MediaAction::Repeat(steps) => {
                    let modes = ["None", "Playlist", "Track"];
                    let current: String = proxy.get_property("LoopStatus").map_err(error)?;
                    let index = modes
                        .iter()
                        .position(|mode| *mode == current)
                        .ok_or("The player returned an unknown repeat mode")?;
                    let next = (index as i64 + i64::from(steps)).rem_euclid(3) as usize;
                    proxy
                        .set_property("LoopStatus", modes[next])
                        .map_err(error)?;
                }
            }
        }
        if let Some(volume) = saved_volume {
            self.muted.insert(player.owner.clone(), volume);
        }
        self.last_player = Some(player.owner.clone());
        Ok(player)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        io::{BufRead, BufReader},
        process::{Child, Command, Stdio},
    };
    use zbus::zvariant::{ObjectPath, Str, Value};

    struct PrivateBus(Child);
    impl Drop for PrivateBus {
        fn drop(&mut self) {
            let _ = self.0.kill();
            let _ = self.0.wait();
        }
    }

    struct FakePlayer {
        playback: String,
        volume: f64,
        shuffle: bool,
        repeat: String,
        offset: i64,
    }

    #[zbus::interface(name = "org.mpris.MediaPlayer2.Player")]
    impl FakePlayer {
        #[zbus(property)]
        fn playback_status(&self) -> &str {
            &self.playback
        }
        #[zbus(property)]
        fn can_control(&self) -> bool {
            true
        }
        #[zbus(property)]
        fn can_play(&self) -> bool {
            true
        }
        #[zbus(property)]
        fn can_pause(&self) -> bool {
            true
        }
        #[zbus(property)]
        fn can_go_next(&self) -> bool {
            true
        }
        #[zbus(property)]
        fn can_go_previous(&self) -> bool {
            false
        }
        #[zbus(property)]
        fn can_seek(&self) -> bool {
            true
        }
        #[zbus(property)]
        fn volume(&self) -> f64 {
            self.volume
        }
        #[zbus(property)]
        fn set_volume(&mut self, value: f64) {
            self.volume = value;
        }
        #[zbus(property)]
        fn shuffle(&self) -> bool {
            self.shuffle
        }
        #[zbus(property)]
        fn set_shuffle(&mut self, value: bool) {
            self.shuffle = value;
        }
        #[zbus(property)]
        fn loop_status(&self) -> &str {
            &self.repeat
        }
        #[zbus(property)]
        fn set_loop_status(&mut self, value: String) {
            self.repeat = value;
        }
        #[zbus(property)]
        fn rate(&self) -> f64 {
            1.0
        }
        #[zbus(property)]
        fn position(&self) -> i64 {
            self.offset
        }
        #[zbus(property)]
        fn metadata(&self) -> HashMap<String, OwnedValue> {
            HashMap::from([
                ("mpris:length".into(), OwnedValue::from(180_000_000_i64)),
                (
                    "mpris:artUrl".into(),
                    OwnedValue::from(Str::from("file:///tmp/fixture-cover.png")),
                ),
                (
                    "xesam:title".into(),
                    OwnedValue::from(Str::from("Native test track")),
                ),
                (
                    "xesam:artist".into(),
                    OwnedValue::try_from(Value::from(vec!["Native Artist"])).unwrap(),
                ),
                (
                    "mpris:trackid".into(),
                    OwnedValue::from(ObjectPath::try_from("/test/track").unwrap()),
                ),
            ])
        }
        fn play_pause(&mut self) {
            self.playback = if self.playback == "Playing" {
                "Paused"
            } else {
                "Playing"
            }
            .into();
        }
        fn next(&mut self) {
            self.offset = 0;
        }
        fn stop(&mut self) {
            self.playback = "Stopped".into();
        }
        fn seek(&mut self, offset: i64) {
            self.offset += offset;
        }
        fn set_position(&mut self, track: ObjectPath<'_>, position: i64) {
            assert_eq!(track.as_str(), "/test/track");
            self.offset = position;
        }
    }

    #[test]
    fn native_bus_media_actions_respect_capabilities_and_restore_volume() {
        // A private daemon isolates the test from the real desktop's media players.
        let mut bus = PrivateBus(
            Command::new("dbus-daemon")
                .args(["--session", "--nofork", "--print-address=1"])
                .stdout(Stdio::piped())
                .spawn()
                .expect("dbus-daemon is required for native integration tests"),
        );
        let mut address = String::new();
        BufReader::new(bus.0.stdout.take().unwrap())
            .read_line(&mut address)
            .unwrap();
        let address = address.trim();
        let server = Builder::address(address)
            .unwrap()
            .name("org.mpris.MediaPlayer2.fixture.instance_123")
            .unwrap()
            .serve_at(
                PATH,
                FakePlayer {
                    playback: "Playing".into(),
                    volume: 0.65,
                    shuffle: false,
                    repeat: "None".into(),
                    offset: 0,
                },
            )
            .unwrap()
            .build()
            .unwrap();
        let mut controller = MediaController {
            connection: Builder::address(address)
                .unwrap()
                .method_timeout(Duration::from_secs(3))
                .build()
                .unwrap(),
            muted: HashMap::new(),
            last_player: None,
        };
        let inventory = controller.players().unwrap();
        assert_eq!(inventory.len(), 1);
        assert_eq!(inventory[0].family, "fixture");
        assert_eq!(inventory[0].title.as_deref(), Some("Native test track"));
        assert_eq!(inventory[0].artist.as_deref(), Some("Native Artist"));
        assert!(
            controller
                .execute("fixture", MediaAction::Previous)
                .is_err()
        );
        assert!(controller.execute("other", MediaAction::PlayPause).is_err());
        controller
            .execute("fixture", MediaAction::PlayPause)
            .unwrap();
        assert_eq!(controller.players().unwrap()[0].playback, "Paused");
        controller.execute("", MediaAction::Volume(-10)).unwrap();
        assert!((controller.players().unwrap()[0].volume.unwrap() - 0.55).abs() < 1e-8);
        controller.execute("", MediaAction::Mute).unwrap();
        assert_eq!(controller.players().unwrap()[0].volume, Some(0.0));
        controller.execute("", MediaAction::Mute).unwrap();
        assert!((controller.players().unwrap()[0].volume.unwrap() - 0.55).abs() < 1e-8);
        controller
            .execute("", MediaAction::Seek(2_000_000))
            .unwrap();
        assert_eq!(
            controller
                .proxy(server.unique_name().unwrap().as_str())
                .unwrap()
                .get_property::<i64>("Position")
                .unwrap(),
            2_000_000
        );
        let player = controller.players().unwrap().remove(0);
        assert_eq!(player.length, Some(180_000_000));
        assert_eq!(player.position, Some(2_000_000));
        assert_eq!(
            player.artwork.as_deref(),
            Some("file:///tmp/fixture-cover.png")
        );
        assert!(
            controller
                .execute(
                    "",
                    MediaAction::SetPosition {
                        owner: player.owner.clone(),
                        track: "/wrong".into(),
                        position: 5_000_000
                    }
                )
                .is_err()
        );
        controller
            .execute(
                "",
                MediaAction::SetPosition {
                    owner: player.owner.clone(),
                    track: player.track.unwrap(),
                    position: 500_000_000,
                },
            )
            .unwrap();
        assert_eq!(controller.players().unwrap()[0].position, Some(180_000_000));
        controller.execute("", MediaAction::Restart).unwrap();
        controller.execute("", MediaAction::Shuffle).unwrap();
        controller.execute("", MediaAction::Repeat(-1)).unwrap();
        let proxy = controller
            .proxy(server.unique_name().unwrap().as_str())
            .unwrap();
        assert_eq!(proxy.get_property::<i64>("Position").unwrap(), 0);
        assert!(proxy.get_property::<bool>("Shuffle").unwrap());
        assert_eq!(proxy.get_property::<String>("LoopStatus").unwrap(), "Track");
        drop(proxy);
        drop(server);
        assert!(controller.players().unwrap().is_empty());
    }
}
