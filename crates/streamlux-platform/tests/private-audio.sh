#!/usr/bin/env bash
set -euo pipefail
fixture_dir=$(mktemp -d /tmp/streamlux-audio-fixture.XXXXXX)
export XDG_RUNTIME_DIR="$fixture_dir/runtime"
export PIPEWIRE_RUNTIME_DIR="$XDG_RUNTIME_DIR"
export XDG_STATE_HOME="$fixture_dir/state"
export XDG_CONFIG_HOME="$fixture_dir/config"
mkdir -m 700 -p "$XDG_RUNTIME_DIR" "$XDG_STATE_HOME" "$XDG_CONFIG_HOME"
pipewire >"$fixture_dir/pipewire.log" 2>&1 &
pipewire_pid=$!
wireplumber_pid=
playback_pids=()
cleanup() {
  for pid in "${playback_pids[@]}"; do kill "$pid" 2>/dev/null || :; wait "$pid" 2>/dev/null || :; done
  if [[ -n "$wireplumber_pid" ]]; then kill "$wireplumber_pid" 2>/dev/null || :; wait "$wireplumber_pid" 2>/dev/null || :; fi
  kill "$pipewire_pid" 2>/dev/null || :; wait "$pipewire_pid" 2>/dev/null || :
  rm -rf -- "$fixture_dir"
}
trap cleanup EXIT
for attempt in $(seq 1 50); do
  if [[ -S "$XDG_RUNTIME_DIR/pipewire-0" ]]; then break; fi
  sleep .1
done
wireplumber --profile policy >"$fixture_dir/wireplumber.log" 2>&1 &
wireplumber_pid=$!
for name in streamlux_test_sink_a streamlux_test_sink_b; do
  pw-cli create-node adapter "{ factory.name=support.null-audio-sink node.name=$name node.description=$name media.class=Audio/Sink object.linger=true audio.position=[ FL FR ] }" >/dev/null
done
for attempt in $(seq 1 50); do
  if wpctl get-volume @DEFAULT_AUDIO_SINK@ >/dev/null 2>&1; then break; fi
  sleep .1
done
for index in 1 2; do
  pw-cat --playback --raw --target streamlux_test_sink_a --properties '{"application.id":"streamlux.fixture","application.name":"Streamlux Fixture"}' - </dev/zero >"$fixture_dir/playback-$index.log" 2>&1 &
  playback_pids+=("$!")
done
export STREAMLUX_PRIVATE_AUDIO_FIXTURE=1
if [[ "$#" -eq 0 ]]; then
  cargo test -p streamlux-platform --locked private_pipewire_controls_volume_mute_and_switches_output -- --ignored
else
  "$@"
fi
