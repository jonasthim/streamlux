use image::{ImageFormat, Rgb, RgbImage};
use streamlux_protocol::{
    DeviceModel, ImageRegion, InputError, InputEvent, InputState, Point, TouchGesture,
    brightness_report, encode_key_image, encode_window_image, key_image_reports,
    partial_window_reports, window_image_reports,
};

fn report(command: u8, data: &[u8]) -> Vec<u8> {
    let mut buffer = vec![1, command];
    buffer.extend_from_slice(&(data.len() as u16).to_le_bytes());
    buffer.extend_from_slice(data);
    buffer.resize(512, 0);
    buffer
}

#[test]
fn plus_keeps_signed_detents_and_independent_held_state() {
    let mut input = InputState::new(DeviceModel::Plus.spec());
    let down = report(3, &[0, 0, 1, 0, 0]);
    assert_eq!(
        input.decode(&down).unwrap(),
        [InputEvent::EncoderPress {
            index: 1,
            pressed: true
        }]
    );
    assert!(input.decode(&down).unwrap().is_empty());
    assert_eq!(
        input.decode(&report(3, &[1, 3, 0xfe, 0, 0])).unwrap(),
        [
            InputEvent::EncoderTurn {
                index: 0,
                ticks: 3,
                held: false
            },
            InputEvent::EncoderTurn {
                index: 1,
                ticks: -2,
                held: true
            },
        ]
    );
    assert_eq!(
        input.release_all(),
        [InputEvent::EncoderPress {
            index: 1,
            pressed: false
        }]
    );
    assert_eq!(
        input.decode(&report(3, &[1, 0, 0x80, 0, 0])).unwrap(),
        [InputEvent::EncoderTurn {
            index: 1,
            ticks: -128,
            held: false
        }]
    );
}

#[test]
fn malformed_reports_do_not_release_held_keys() {
    let mut input = InputState::new(DeviceModel::Plus.spec());
    let first = report(0, &[1, 0, 0, 0, 0, 0, 0, 0]);
    assert_eq!(
        input.decode(&first).unwrap(),
        [InputEvent::Key {
            index: 0,
            pressed: true
        }]
    );
    assert_eq!(input.decode(&[1, 0, 8, 0, 0]), Err(InputError::Truncated));
    assert_eq!(
        input.decode(&report(0, &[0, 0, 0, 0, 0, 0, 2, 0])),
        Err(InputError::InvalidButtonState)
    );
    assert!(input.decode(&first).unwrap().is_empty());
    assert_eq!(
        input.decode(&report(0, &[0; 8])).unwrap(),
        [InputEvent::Key {
            index: 0,
            pressed: false
        }]
    );
}

#[test]
fn legacy_keys_reverse_columns_and_neo_sensors_have_separate_events() {
    let mut input = InputState::new(DeviceModel::Original.spec());
    let mut original = vec![1; 1];
    original.extend([0; 15]);
    original[5] = 1;
    original[11] = 1;
    assert_eq!(
        input.decode(&original).unwrap(),
        [
            InputEvent::Key {
                index: 0,
                pressed: true
            },
            InputEvent::Key {
                index: 14,
                pressed: true
            }
        ]
    );
    assert_eq!(
        input.release_all(),
        [
            InputEvent::Key {
                index: 0,
                pressed: false
            },
            InputEvent::Key {
                index: 14,
                pressed: false
            }
        ]
    );
    let mut neo = InputState::new(DeviceModel::Neo.spec());
    let mut keys = [0; 10];
    keys[7] = 1;
    keys[8] = 1;
    assert_eq!(
        neo.decode(&report(0, &keys)).unwrap(),
        [
            InputEvent::Key {
                index: 7,
                pressed: true
            },
            InputEvent::TouchPoint {
                index: 0,
                pressed: true
            }
        ]
    );
}

#[test]
fn plus_xl_touch_coordinates_and_last_encoder() {
    let mut input = InputState::new(DeviceModel::PlusXl.spec());
    let event = input.decode(&report(3, &[1, 0, 0, 0, 0, 0, 0xff])).unwrap();
    assert_eq!(
        event,
        [InputEvent::EncoderTurn {
            index: 5,
            ticks: -1,
            held: false
        }]
    );
    let mut touch = [0; 14];
    touch[0] = 3;
    touch[2..4].copy_from_slice(&1199_u16.to_le_bytes());
    touch[4..6].copy_from_slice(&99_u16.to_le_bytes());
    touch[6..8].copy_from_slice(&900_u16.to_le_bytes());
    assert_eq!(
        input.decode(&report(2, &touch)).unwrap(),
        [InputEvent::Touch(TouchGesture::Swipe {
            start: Point { x: 1199, y: 99 },
            end: Point { x: 900, y: 0 }
        })]
    );
    touch[2..4].copy_from_slice(&1200_u16.to_le_bytes());
    assert_eq!(
        input.decode(&report(2, &touch)),
        Err(InputError::InvalidCoordinate)
    );
}

#[test]
fn original_bitmap_two_chunks_match_legacy_wire_layout() {
    let model = DeviceModel::Original.spec();
    let frame = RgbImage::from_pixel(72, 72, Rgb([120, 55, 33]));
    let bmp = encode_key_image(model, &frame).unwrap();
    assert_eq!(bmp.len(), 15606);
    let packets = key_image_reports(model, 0, &bmp).unwrap();
    assert_eq!(packets.len(), 2);
    assert_eq!(packets[0].len(), 8191);
    assert_eq!(&packets[0][..6], &[2, 1, 1, 0, 0, 5]);
    assert_eq!(&packets[1][..6], &[2, 1, 2, 0, 1, 5]);
    let rebuilt: Vec<u8> = packets
        .iter()
        .flat_map(|packet| packet[16..16 + 7803].iter().copied())
        .collect();
    assert_eq!(rebuilt, bmp);
    assert_eq!(
        image::load_from_memory_with_format(&rebuilt, ImageFormat::Bmp)
            .unwrap()
            .to_rgb8(),
        frame
    );
    assert_eq!(
        &brightness_report(model, 63).unwrap()[..6],
        &[5, 0x55, 0xaa, 0xd1, 1, 63]
    );
}

#[test]
fn modern_key_and_touch_transfer_headers_and_padding() {
    let model = DeviceModel::Plus.spec();
    let data: Vec<u8> = (0..2200).map(|i| (i % 251) as u8).collect();
    let keys = key_image_reports(model, 7, &data).unwrap();
    assert_eq!(keys.len(), 3);
    assert_eq!(&keys[0][..8], &[2, 7, 7, 0, 0xf8, 3, 0, 0]);
    assert_eq!(&keys[2][..8], &[2, 7, 7, 1, 0xa8, 0, 2, 0]);
    assert!(keys[2][8 + 168..].iter().all(|byte| *byte == 0));
    let touch = window_image_reports(model, &data).unwrap();
    assert_eq!(touch.len(), 3);
    assert_eq!(
        &touch[0][..16],
        &[2, 12, 0, 0, 0, 0, 0x20, 3, 100, 0, 0, 0, 0, 0xf0, 3, 0]
    );
    let rebuild: Vec<_> = touch
        .iter()
        .flat_map(|p| {
            let len = u16::from_le_bytes([p[13], p[14]]) as usize;
            p[16..16 + len].iter().copied()
        })
        .collect();
    assert_eq!(rebuild, data);
    assert!(
        partial_window_reports(
            model,
            ImageRegion {
                x: 790,
                y: 0,
                width: 20,
                height: 100
            },
            &data
        )
        .is_err()
    );
    assert!(key_image_reports(model, 8, &data).is_err());
    assert!(brightness_report(model, 101).is_err());
}

#[test]
fn classic_images_are_baseline_jpeg_and_mini_is_bmp() {
    let classic = DeviceModel::Classic2019.spec();
    let mut frame = RgbImage::from_pixel(72, 72, Rgb([255, 0, 0]));
    for y in 0..36 {
        for x in 0..36 {
            frame.put_pixel(x, y, Rgb([0, 0, 255]));
        }
    }
    let jpeg = encode_key_image(classic, &frame).unwrap();
    assert_eq!(&jpeg[..2], &[0xff, 0xd8]);
    let rebuilt = image::load_from_memory_with_format(&jpeg, ImageFormat::Jpeg)
        .unwrap()
        .to_rgb8();
    assert!(
        rebuilt.get_pixel(60, 60)[2] > 200,
        "classic image should rotate 180 degrees"
    );
    let mini = DeviceModel::Mini.spec();
    let bmp = encode_key_image(mini, &RgbImage::new(80, 80)).unwrap();
    let reports = key_image_reports(mini, 5, &bmp).unwrap();
    assert_eq!(&reports[0][..6], &[2, 1, 0, 0, 0, 5]);
    assert_eq!(reports.last().unwrap()[4], 1);
    assert_eq!(reports.last().unwrap().len(), 1024);
    let neo = DeviceModel::Neo.spec();
    let image = encode_window_image(neo, &RgbImage::new(248, 58)).unwrap();
    assert_eq!(
        &window_image_reports(neo, &image).unwrap()[0][..2],
        &[2, 11]
    );
}

#[test]
fn studio_and_galleon_use_native_led_and_display_reports() {
    use streamlux_protocol::{encoder_light_reports, keepalive_report};
    let studio = DeviceModel::from_usb(0x0fd9, 0x00aa).unwrap().spec();
    assert_eq!(studio.key_count(), 32);
    let lights = encoder_light_reports(studio, 0, 40, [58, 115, 94]).unwrap();
    assert_eq!(&lights[0][..3], &[2, 15, 0]);
    assert_eq!(
        lights[0][3..]
            .as_chunks::<3>()
            .0
            .iter()
            .filter(|rgb| rgb.iter().any(|byte| *byte != 0))
            .count(),
        8
    );
    assert_eq!(lights[1], vec![2, 16, 0, 58, 115, 94]);
    let galleon = DeviceModel::from_usb(0x1b1c, 0x2b18).unwrap().spec();
    assert_eq!(galleon.key_count(), 12);
    assert_eq!(&keepalive_report(galleon).unwrap()[..2], &[3, 0x27]);
    let rings = encoder_light_reports(galleon, 0, 50, [1, 2, 3]).unwrap();
    assert_eq!(
        rings.iter().map(|report| report[2]).collect::<Vec<_>>(),
        [5, 4, 7, 6]
    );
    assert_eq!(&rings[1][3..6], &[1, 2, 3]);
    assert_eq!(&rings[2][3..6], &[0, 0, 0]);
    let screen = window_image_reports(galleon, &[0x01; 1024]).unwrap();
    assert_eq!(&screen[0][..10], &[2, 12, 0, 0, 0, 0, 0xd0, 2, 0x80, 1]);
    let mut input = InputState::new(galleon);
    assert_eq!(
        input.decode(&report(3, &[1, 0xff, 2])).unwrap(),
        [
            InputEvent::EncoderTurn {
                index: 0,
                ticks: -1,
                held: false
            },
            InputEvent::EncoderTurn {
                index: 1,
                ticks: 2,
                held: false
            }
        ]
    );
}
