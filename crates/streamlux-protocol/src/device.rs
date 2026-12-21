#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Protocol {
    Original,
    Mini,
    Modern,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PixelSize {
    pub width: u16,
    pub height: u16,
}

impl PixelSize {
    pub const fn new(width: u16, height: u16) -> Self {
        Self { width, height }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ImageEncoding {
    Bmp,
    Jpeg,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DeviceModel {
    Original,
    Classic2019,
    Mk2,
    Scissor,
    ClassicModule,
    Mini,
    Mini2022,
    MiniDiscord,
    MiniModule,
    Xl,
    Xl2022,
    XlModule,
    Plus,
    PlusXl,
    Neo,
    Pedal,
    Studio,
    Galleon100,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EncoderLights {
    None,
    Studio,
    Galleon,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct DeviceSpec {
    pub name: &'static str,
    pub protocol: Protocol,
    pub columns: u8,
    pub rows: u8,
    pub encoders: u8,
    pub touch_points: u8,
    pub key_image: Option<PixelSize>,
    pub window_image: Option<PixelSize>,
    pub touch_window: bool,
    pub partial_window: bool,
    pub host_keepalive: bool,
    pub encoder_lights: EncoderLights,
    pub key_encoding: ImageEncoding,
    pub key_rotation: u16,
    pub window_rotation: u16,
}

impl DeviceSpec {
    pub const fn key_count(self) -> u8 {
        self.columns * self.rows
    }

    pub const fn input_buttons(self) -> u8 {
        self.key_count() + self.touch_points
    }

    pub const fn input_report_size(self) -> usize {
        match self.protocol {
            Protocol::Original => 17,
            Protocol::Mini => 65,
            Protocol::Modern => 512,
        }
    }

    pub const fn output_report_size(self) -> usize {
        match self.protocol {
            Protocol::Original => 8191,
            Protocol::Mini | Protocol::Modern => 1024,
        }
    }

    pub const fn feature_report_size(self) -> usize {
        match self.protocol {
            Protocol::Original => 17,
            Protocol::Mini | Protocol::Modern => 32,
        }
    }

    /// First-generation buttons appear right-to-left on the wire, row by row.
    pub const fn wire_key(self, logical: u8) -> Option<u8> {
        if logical >= self.input_buttons() {
            return None;
        }
        if matches!(self.protocol, Protocol::Original) {
            let row = logical / self.columns;
            let column = logical % self.columns;
            return Some(row * self.columns + (self.columns - 1 - column));
        }
        Some(logical)
    }
}

const fn modern(name: &'static str, columns: u8, rows: u8, pixels: u16) -> DeviceSpec {
    DeviceSpec {
        name,
        protocol: Protocol::Modern,
        columns,
        rows,
        encoders: 0,
        touch_points: 0,
        key_image: Some(PixelSize::new(pixels, pixels)),
        window_image: None,
        touch_window: false,
        partial_window: false,
        host_keepalive: false,
        encoder_lights: EncoderLights::None,
        key_encoding: ImageEncoding::Jpeg,
        key_rotation: 180,
        window_rotation: 180,
    }
}

const fn mini(name: &'static str) -> DeviceSpec {
    DeviceSpec {
        name,
        protocol: Protocol::Mini,
        key_encoding: ImageEncoding::Bmp,
        key_rotation: 90,
        ..modern(name, 3, 2, 80)
    }
}

const fn plus(
    name: &'static str,
    columns: u8,
    rows: u8,
    pixels: u16,
    encoders: u8,
    width: u16,
) -> DeviceSpec {
    DeviceSpec {
        name,
        encoders,
        window_image: Some(PixelSize::new(width, 100)),
        touch_window: true,
        partial_window: true,
        key_rotation: 0,
        window_rotation: 0,
        ..modern(name, columns, rows, pixels)
    }
}

impl DeviceModel {
    pub const fn from_usb(vendor: u16, product: u16) -> Option<Self> {
        if vendor == 0x1b1c && product == 0x2b18 {
            return Some(Self::Galleon100);
        }
        if vendor != 0x0fd9 {
            return None;
        }
        Some(match product {
            0x0060 => Self::Original,
            0x0063 => Self::Mini,
            0x006c => Self::Xl,
            0x006d => Self::Classic2019,
            0x0080 => Self::Mk2,
            0x0084 => Self::Plus,
            0x0086 => Self::Pedal,
            0x008f => Self::Xl2022,
            0x0090 => Self::Mini2022,
            0x009a => Self::Neo,
            0x00a5 => Self::Scissor,
            0x00aa => Self::Studio,
            0x00b3 => Self::MiniDiscord,
            0x00b8 => Self::MiniModule,
            0x00b9 => Self::ClassicModule,
            0x00ba => Self::XlModule,
            0x00c6 => Self::PlusXl,
            _ => return None,
        })
    }

    pub const fn spec(self) -> DeviceSpec {
        match self {
            Self::Original => DeviceSpec {
                protocol: Protocol::Original,
                key_encoding: ImageEncoding::Bmp,
                key_rotation: 0,
                ..modern("Stream Deck (2017)", 5, 3, 72)
            },
            Self::Classic2019 => modern("Stream Deck (2019)", 5, 3, 72),
            Self::Mk2 => modern("Stream Deck MK.2", 5, 3, 72),
            Self::Scissor => modern("Stream Deck MK.2 Scissor", 5, 3, 72),
            Self::ClassicModule => modern("Stream Deck 15-Key Module", 5, 3, 72),
            Self::Mini => mini("Stream Deck Mini"),
            Self::Mini2022 => mini("Stream Deck Mini (2022)"),
            Self::MiniDiscord => mini("Stream Deck Mini Discord"),
            Self::MiniModule => mini("Stream Deck 6-Key Module"),
            Self::Xl => modern("Stream Deck XL", 8, 4, 96),
            Self::Xl2022 => modern("Stream Deck XL (2022)", 8, 4, 96),
            Self::XlModule => modern("Stream Deck 32-Key Module", 8, 4, 96),
            Self::Plus => plus("Stream Deck +", 4, 2, 120, 4, 800),
            Self::PlusXl => plus("Stream Deck + XL", 9, 4, 112, 6, 1200),
            Self::Neo => DeviceSpec {
                touch_points: 2,
                window_image: Some(PixelSize::new(248, 58)),
                ..modern("Stream Deck Neo", 4, 2, 96)
            },
            Self::Studio => DeviceSpec {
                encoders: 2,
                key_image: Some(PixelSize::new(80, 120)),
                key_rotation: 0,
                encoder_lights: EncoderLights::Studio,
                ..modern("Stream Deck Studio", 16, 2, 80)
            },
            Self::Galleon100 => DeviceSpec {
                encoders: 2,
                key_image: Some(PixelSize::new(160, 160)),
                window_image: Some(PixelSize::new(720, 384)),
                key_rotation: 0,
                window_rotation: 0,
                partial_window: true,
                host_keepalive: true,
                encoder_lights: EncoderLights::Galleon,
                ..modern("Galleon 100 SD", 3, 4, 160)
            },
            Self::Pedal => DeviceSpec {
                key_image: None,
                ..modern("Stream Deck Pedal", 3, 1, 0)
            },
        }
    }
}
